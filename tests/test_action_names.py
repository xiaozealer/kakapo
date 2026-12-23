"""Agent arguments must point to the intended saved label, including overlapping names."""
import pytest

from kakapo.studio.conversation.selection import names_in


@pytest.mark.parametrize("text,choices,expected", [
    ("Open ‘Blue Moon Collection’", ["Blue", "Blue Moon"], set()),
    ("Play “June” next to June Harbor", ["June", "June Harbor", "Harbor"], {"June", "June Harbor"}),
    ("Use the Harbor  studio read", ["Harbor", "Harbor Studio", "Studio"], {"Harbor Studio"}),
    ("Pick sample_alpha or Samantha", ["Sam", "alpha", "sample"], set()),
    ("Use 10 instead", ["1", "10"], {"10"}),
    ("Compare Dawn Rain Air", ["Dawn Rain", "Rain Air", "Rain"], {"Dawn Rain", "Rain Air"}),
    ("Compare Zoe\u0308 with ZOË", ["Zoë", "ZOË", "Zo"], {"Zoë", "ZOË"}),
    ("请打开《冬季，别改》", ["冬季", "冬季，别改"], {"冬季，别改"}),
    ("先听阿宁姐姐演的，再试Jo", ["阿宁", "阿宁姐姐", "Jo"], {"阿宁姐姐", "Jo"}),
    ("Inspect +Night [Mix] (1)", ["+Night [Mix] (1)", "Mix", None, ""], {"+Night [Mix] (1)"}),
])
def test_resolve_complete_names(text, choices, expected):
    assert names_in(text, iter(choices)) == expected
