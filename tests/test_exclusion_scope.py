"""Issue #3: an excluded sense of a word ("diffusion" in image generation) kept coming back. Model-free checks of the path
from the exclusion to the screening and to the search; the behaviour of the real models is measured apart."""
from litsynth.study import edit, protocol, screen
from litsynth.study.protocol import Protocol

EXCL = "Papers about diffusion models for image generation"


def plan(**kw):
    return Protocol(methods=["review"], question="Influence maximization under independent cascade (IC) and linear threshold (LT)",
                    research_questions=["Which algorithms scale?"], inclusion=["Studies diffusion on social networks (IC or LT)"],
                    exclusion=kw.pop("exclusion", []),
                    queries=kw.pop("queries", [{"source": "openalex", "query": '"influence maximization" AND diffusion'}]), **kw)


def test_exclusion_reaches_the_screening_prompt():
    text = screen.plan_text(plan(exclusion=[EXCL]))
    assert f"E1: {EXCL}" in text and "I1: Studies diffusion on social networks" in text


def test_screening_prompt_asks_to_cite_the_exclusion_criterion():
    assert "E2" in screen.BASE and "exclude" in screen.TITLE_SYS


def test_new_exclusion_with_same_queries_is_flagged():
    old, new = plan(), plan(exclusion=[EXCL])
    assert edit.exclusion_not_in_search(old, new) == [EXCL]
    # same exclusion already there: nothing new to say
    assert edit.exclusion_not_in_search(new, new) == []


def test_exclusion_that_also_changed_the_queries_is_not_flagged():
    narrowed = [{"source": "openalex", "query": '"influence maximization" AND diffusion NOT "image generation"'}]
    assert edit.exclusion_not_in_search(plan(), plan(exclusion=[EXCL], queries=narrowed)) == []


def test_advisor_is_told_to_keep_excluded_senses_out_of_the_queries():
    assert "ANDNOT" in protocol.SYSTEM and "diffusion" in protocol.SYSTEM and "only acts at screening" in protocol.SYSTEM


def test_excluded_words_are_found_in_every_syntax():
    from litsynth.study import querystring
    cases = {
        '("a" OR "b") AND c NOT ("image generation" OR "text-to-image")': ["image generation", "text-to-image"],
        'TITLE-ABS-KEY(("a") AND NOT ("b" OR c))': ["b", "c"],
        '(abs:"a" OR abs:b) AND abs:c ANDNOT abs:image': ["image"],
        '(abs:a) ANDNOT (abs:"x y" OR abs:z)': ["x y", "z"],
        '(("a b" | c) + d) + -e': ["e"],
        '(("a b" | c) + d) + -("x" | y)': ["x", "y"],
        '"influence maximization" AND diffusion': [],
        'TITLE-ABS-KEY(x-ray AND "text-to-image")': [],
    }
    for query, want in cases.items():
        assert querystring.excluded(query) == want, query


def test_plan_summary_lists_the_words_kept_out():
    from litsynth.study.guide import Guide
    p = plan(queries=[{"source": "openalex", "query": 'a NOT ("Image generation" OR medicine)'},
                      {"source": "arxiv", "query": "abs:a ANDNOT abs:image ANDNOT abs:medicine"}])
    assert Guide.kept_out(p) == ["Image generation", "medicine", "image"]
    assert Guide.kept_out(plan()) == []
