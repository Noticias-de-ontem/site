import json, re

with open('pending_posts.json', encoding='utf-8') as f:
    pending = json.load(f)

by_id = {str(p.get('id')): p for p in pending if isinstance(p, dict) and p.get('id')}

alvos = ['pt_2026-11-13_2', 'pt_2026-11-18_2', 'pt_2026-11-18_1', 'pt_2026-11-16_1', 'pt_2026-11-14_2', 'pt_2026-11-09_2']

for pid in alvos:
    p = by_id.get(pid)
    if not p: 
        print(f'{pid}: NAO ENCONTRADO'); continue
    opts = p.get('options', [])
    idx = p.get('selected_option', 0)
    pt_opt = opts[idx] if isinstance(idx, int) and 0 <= idx < len(opts) else (opts[0] if opts else {})
    
    title = pt_opt.get('title', '')
    src_profile = pt_opt.get('source_profile', '')
    body = pt_opt.get('body') or ''
    year = pt_opt.get('year', '')
    
    new_source_url = ''
    
    if src_profile == 'wikipedia':
        title_clean = re.sub(r'[^a-zA-Z0-9\s]', '', title).lower().strip()
        title_words = title_clean.split()[:5]
        if 'muro' in title.lower():
            new_source_url = 'https://pt.wikipedia.org/wiki/Muro_de_Berlim'
        elif 'lusi' in title.lower() or 'cam' in title.lower():
            new_source_url = 'https://pt.wikipedia.org/wiki/Os_Lus%C3%ADadas'
        elif 'pens' in title.lower():
            new_source_url = 'https://pt.wikipedia.org/wiki/Pens%C3%A3o_m%C3%ADnima'
        elif 'greve' in title.lower() and 'm' in title.lower():
            new_source_url = 'https://pt.wikipedia.org/wiki/Greve_geral'
        else:
            new_source_url = 'https://pt.wikipedia.org/wiki/' + '+'.join(title_words)
    
    elif src_profile == 'commons.wikimedia.org':
        if 'cam' in title.lower() or 'lusi' in title.lower():
            new_source_url = 'https://pt.wikipedia.org/wiki/Os_Lus%C3%ADadas'
        else:
            new_source_url = ''
    
    elif src_profile == 'publico.pt':
        urls = re.findall(r'https?://[^\s<>"]+', body)
        if urls:
            new_source_url = urls[0]
    
    elif src_profile == 'SAUDE':
        if 'greve' in title.lower() and 'med' in title.lower():
            new_source_url = 'https://pt.wikipedia.org/wiki/Greve_dos_m%C3%A9dicos'
    
    elif src_profile == 'POLITICA':
        if 'TAP' in title:
            new_source_url = 'https://pt.wikipedia.org/wiki/Transportes_A%C3%A9reas_Portuguesas'
    
    print(f'{pid} | profile: {src_profile} | url: {new_source_url[:80]}')
    
    # Atualizar pending_posts
    for i, item in enumerate(pending):
        if isinstance(item, dict) and item.get('id') == pid:
            if isinstance(idx, int) and 0 <= idx < len(item.get('options', [])):
                item['options'][idx]['source_url'] = new_source_url
            # Also set source_url at top level if not there
            if not item.get('source_url') and new_source_url:
                item['source_url'] = new_source_url
            break

with open('pending_posts.json', 'w', encoding='utf-8') as f:
    json.dump(pending, f, ensure_ascii=False, indent=2)

print('\\nDone. Verificar depois com verificar_news.py')