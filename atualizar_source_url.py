import json

with open('pending_posts.json', encoding='utf-8') as f:
    pending = json.load(f)

# Mapear title -> source_url do Wikipedia
mapping = {
    'pt_2026-11-13_2': 'https://pt.wikipedia.org/wiki/Pens%C3%A3o_m%C3%ADnima',  # Pensões mínimas
    'pt_2026-11-18_2': 'https://pt.wikipedia.org/wiki/Privatizacao_da_TAP',  # PJ/TAP
    'pt_2026-11-18_1': 'https://pt.wikipedia.org/wiki/Contrato_de_arrendamento',  # Comerciantes arrendamento
    'pt_2026-11-16_1': 'https://pt.wikipedia.org/wiki/Greve_dos_m%C3%A9dicos',  # Médicos greve
}

for pid, url in mapping.items():
    for item in pending:
        if isinstance(item, dict) and item.get('id') == pid:
            # Atualizar source_url no option selecionado
            opts = item.get('options', [])
            idx = 0
            if opts and isinstance(idx, int) and 0 <= idx < len(opts):
                opts[idx]['source_url'] = url
            # Also set at top level
            item['source_url'] = url
            print(f'Atualizado {pid}: {url}')
            break

with open('pending_posts.json', 'w', encoding='utf-8') as f:
    json.dump(pending, f, ensure_ascii=False, indent=2)

print('Done.')