"""Report a completed production workflow; uses only Python's standard library."""
import json
import os
from pathlib import Path
import re
import time
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

URL = 'https://postmark-admin.joas0123.workers.dev/api/notification-report'


def main():
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf8'))
    run = event['workflow_run']
    if run.get('head_repository', {}).get('full_name') != 'zhuya-tw/postmark-collection' or run.get('head_branch') != 'main':
        raise RuntimeError('不處理其他來源的工作流程')
    token = os.environ.get('POSTMARK_REPORT_TOKEN', '')
    if not re.fullmatch(r'[a-f0-9]{64}', token):
        raise RuntimeError('通知專用私密設定缺漏')
    payload = json.dumps({'run':dict(id=run['id'], number=run['run_number'], attempt=run['run_attempt'], conclusion=run['conclusion'])}).encode()
    for attempt in range(3):
        try:
            request = Request(URL, data=payload, headers={'Content-Type':'application/json','Authorization':'Bearer '+token,
                              'User-Agent':'PostmarkCollection/1.0 (+https://github.com/zhuya-tw/postmark-collection)'})
            with urlopen(request, timeout=30) as response:
                result = json.load(response)
            print('通知狀態已處理' if result.get('enabled') else '獨立 email 尚未啟用，保留現有 GitHub 通知')
            return
        except (URLError, HTTPError, ValueError) as error:
            # Status only: never print request headers, tokens or response bodies.
            print('通知端點回應 HTTP '+str(error.code) if isinstance(error, HTTPError)
                  else '通知端點連線或回應格式異常', flush=True)
            if attempt < 2:
                time.sleep(5 * (attempt+1))
    raise RuntimeError('異常／恢復通知處理失敗，請檢查管理後端寄信狀態')


if __name__ == '__main__':
    main()
