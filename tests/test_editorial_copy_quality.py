from editorial_copy_rules import (has_incomplete_copy, has_truncated_headline, has_unfinished_sentence,
                                 headline_summary_share_subject)


def test_generated_copy_must_finish_before_the_display_boundary():
    assert has_unfinished_sentence("O serviço mantém os balcões em funcionamento até")
    assert has_unfinished_sentence("O serviço mantém os balcões em funcionamento")
    assert not has_unfinished_sentence("O serviço mantém os balcões em funcionamento.")
    assert has_truncated_headline("A nova medida entra em vigor a partir")
    assert has_truncated_headline("x" * 70)
    assert not has_truncated_headline("Serviço anuncia nova medida")


def test_incomplete_sentences_and_caption_footer():
    assert has_incomplete_copy("O tribunal decidiu manter o acesso com")
    assert has_incomplete_copy("A companhia anunciou o regresso ao")
    assert has_incomplete_copy("A proposta foi aprovada (por maioria.")
    assert has_incomplete_copy('A decisão foi "aprovada.')
    assert has_incomplete_copy("A proposta foi aprovada,\n\nEste post apenas recorda o passado.")
    assert not has_incomplete_copy("A proposta foi aprovada.\n\nEste post apenas recorda o passado.")


def test_subject_matching_does_not_accept_unrelated_prefixes():
    assert not headline_summary_share_subject("A comissão decidiu", "O comissário apresentou o relatório.")
    assert headline_summary_share_subject("Os ministros decidiram", "O ministro anunciou a decisão.")
