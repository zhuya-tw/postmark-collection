"""Skip a scheduled run only if its own UTC slot already has a successful backup."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from urllib.error import URLError
from urllib.request import Request, urlopen


def scheduled_slot(schedule, created_at):
    match = re.fullmatch(r'(\d{1,2}) (\d{1,2}) \* \* \*', schedule)
    if not match:
        return None
    created = datetime.fromisoformat(created_at).astimezone(timezone.utc)
    minute, hour = map(int, match.groups())
    slot = created.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if slot > created:
        slot -= timedelta(days=1)
    # GitHub exposes the cron expression and creation time, not the intended date.
    # Leave unusually old or ambiguous schedules alone.
    if created - slot > timedelta(hours=12):
        return None
    return int(slot.timestamp()) * 1000


def covered_by(runs, slot):
    if slot is None:
        return None
    prefix = f'補跑郵戳同步 {slot}-'
    for run in runs:
        if (run.get('event') == 'workflow_dispatch'
                and run.get('head_branch') == 'main'
                and run.get('status') == 'completed'
                and run.get('conclusion') == 'success'
                and run.get('display_title', '').startswith(prefix)):
            return run['id']
    return None


def main():
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8'))
    api = os.environ['GITHUB_API_URL'] + '/repos/' + os.environ['GITHUB_REPOSITORY'] + '/actions'

    def get(path):
        request = Request(api + path, headers={
            'Authorization': 'Bearer ' + os.environ['GH_TOKEN'],
            'Accept': 'application/vnd.github+json',
        })
        with urlopen(request, timeout=12) as response:
            return json.load(response)

    try:
        run = get('/runs/' + os.environ['GITHUB_RUN_ID'])
        slot = scheduled_slot(event.get('schedule', ''), run['created_at'])
        backup = None
        if slot is not None:
            runs = get('/workflows/publish.yml/runs?branch=main&event=workflow_dispatch&per_page=30')
            backup = covered_by(runs['workflow_runs'], slot)
    except (URLError, TimeoutError, ValueError, KeyError, TypeError):
        print('無法確認備援發布，照常同步。')
        return
    if backup is not None:
        print(f'同一時段的備援執行已成功：{backup}')
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            output.write('covered=true\n')


if __name__ == '__main__':
    main()
