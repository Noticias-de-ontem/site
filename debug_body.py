import json, codecs
with open('pending_posts.json', encoding='utf-8') as f:
    pending = json.load(f)

alvos = ['pt_2026-11-13_2', 'pt_2026-11-18_2', 'pt_2026-11-18_1', 'pt_2026-11-16_1']
for pid in alvos:
    item = next((x for x in pending if x.get('id') == pid), None)
    if item:
        print('=== ' + pid + ' ===')
        body = item.get('body', '') or ''
        print('  body: ' + body[:300])
        print('  source_url: ' + str(item.get('source_url')))
        opts = item.get('options', [])
        if opts:
            idx = 0
            opt = opts[idx] if idx < len(opts) else {}
            print('  opt source_url: ' + str(opt.get('source_url')))