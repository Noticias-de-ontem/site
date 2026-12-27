import pregenerator as p


def test_shadow_comparison_rejects_fact_borrowed_from_another_option():
    options = {
        1: [
            {
                "title": "Hospital inaugura unidade neonatal em Santa Maria",
                "summary": "A unidade abriu com dez vagas para cuidados intensivos neonatais.",
                "article_url": "https://example.test/hospital",
            },
            {
                "title": "Governo aprova novo sistema de reembolso de embalagens",
                "summary": "O sistema foi aprovado para aumentar as metas nacionais de reciclagem.",
                "article_url": "https://example.test/embalagens",
            },
        ]
    }
    payload = {
        "recommendations": [{
            "slot": 1,
            "selected_option": 0,
            "reason": "A inauguração da unidade neonatal tem impacto coletivo mais direto.",
            "fact": "O Governo aprovou um sistema nacional de reembolso de embalagens.",
        }]
    }
    assert not p._valid_shadow_comparison(payload, options)


def test_shadow_comparison_accepts_fact_supported_by_selected_option():
    options = {
        1: [{
            "title": "Hospital inaugura unidade neonatal em Santa Maria",
            "summary": "A unidade abriu com dez vagas para cuidados intensivos neonatais.",
            "article_url": "https://example.test/hospital",
        }]
    }
    payload = {
        "recommendations": [{
            "slot": 1,
            "selected_option": 0,
            "reason": "A unidade neonatal acrescenta capacidade hospitalar concreta.",
            "fact": "A unidade abriu com dez vagas de cuidados intensivos neonatais.",
        }]
    }
    assert p._valid_shadow_comparison(payload, options)
