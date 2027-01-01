"""What the script splitter takes for granted is a book's to change (script.Rules, a book's script_options)."""
import json
import os
from unittest import mock

import pytest

from kakapo import books, script
from tests.helpers import WorkspaceCase

GERMAN = script.RULES.for_language("de")


def cut(text, rules=GERMAN):
    return script.sentences(text, True, rules.abbreviations, rules.pack)


def test_the_built_in_rules_are_unchanged_without_options():
    assert script.Rules.of(None) == script.RULES == script.Rules.of({})


@pytest.mark.parametrize("text", ["Er wohnt in Haus Nr. 5 am Markt.", "Er sucht eine Wohnung bzw. Haus.", "Sie kam am 23. Mai an.",
                                  "Das war im 12. Jahrhundert.", "Er wohnt im 3. Stock.", "Lies das 2. Kapitel.", "Ich rufe zum 5. Mal an.",
                                  "Es kostet ca. 20 Euro.", "Er wohnt in der Kant Str. 4 oben.", "Nimm Obst, z.B. Äpfel.",
                                  "Am Ende des 19. Jahrhunderts begann es.",
                                  "Am 3. October reisten wir ab.", "Sie gehört zur 7. Feldkompagnie.", "Er starb am 1. Sept. 1870 dort.",
                                  "Es war sein 50. Geburtstag.", "Sie kämpften im 2. Jägerbataillon.",
                                  "Er starb im 34. Lebensjahre in Rom.", "Das war unter der 12. Dynastie.",
                                  # two digits: one digit never ends a sentence anyway
                                  "Er wohnt im 13. Stock.", "Lies das 12. Kapitel.", "Ich rufe zum 10. Mal an.",
                                  "Im 20. Jh. Berlins wuchs viel.", "Am 12. Jan. 1870 ging er.", "Am 12. Feb. 1870 ging er.",
                                  "Am 12. Aug. 1870 ging er.", "Am 12. Nov. 1870 ging er.", "Am 12. Septbr. 1870 ging er.",
                                  "Er wohnt in der Hauptstr. 4 oben.", "Dann kam Hr. Meier herein.", "Dann kam Fr. Meier herein.",
                                  "Das steht in Bd. 12 der Ausgabe.",
                                  "Er wohnt im 21. Bezirk.", "Wir kommen am 1. Sonntag im Advent.", "Es war der 3. Freitag im Mai."])
def test_german_abbreviations_and_ordinals_do_not_end_a_sentence(text):
    assert cut(text) == [text]


@pytest.mark.parametrize("text, pieces", [("Es war 1989. Dann ging er.", ["Es war 1989.", "Dann ging er."]),
                                       ("Er zählte bis 12. Dann ging er.", ["Er zählte bis 12.", "Dann ging er."]),
                                       ("Das war 1914. August war heiß.", ["Das war 1914.", "August war heiß."]),
                                       ("Er ist 12. Maier lacht.", ["Er ist 12.", "Maier lacht."]),
                                       ("Er zahlte 3,50. August kam.", ["Er zahlte 3,50.", "August kam."]),
                                       ("Es war 10:15. April begann.", ["Es war 10:15.", "April begann."]),
                                       ("Er kam um 12. Montag war frei.", ["Er kam um 12.", "Montag war frei."]),
                                       ("Wir sehen uns um 18. Sonntag geht nicht.", ["Wir sehen uns um 18.", "Sonntag geht nicht."]),
                                       ("I met Jan. He left.", ["I met Jan.", "He left."]),
                                       ("It took one hr. Then we left.", ["It took one hr.", "Then we left."])])
def test_a_sentence_ending_in_a_number_still_ends(text, pieces):
    assert cut(text) == pieces


@pytest.mark.parametrize("text", ["Er wohnt seit dem 23. Mai nicht mehr in Haus Nr. 5 am Markt.",
                                  "Das war nicht mehr im 12. Jahrhundert.", "Das war nicht mehr im 20. Jh. der Stadt."])
def test_german_text_is_split_by_the_german_rules(text):
    rules = script.Rules.of({"line_length": [20, 20]})  # no joining, so a wrong cut shows
    assert [x for _, x in script.segments(text, rules)[0]] == [text]
    lines, _ = script.split_text(text, [], use_llm=False, rules=rules)
    assert [x["text"] for x in lines] == [text]


@pytest.mark.parametrize("text, pieces", [
    ("He was in room 12. April was there.", ["He was in room 12.", "April was there."]),
    ("Hij zat in kamer 12. April was er ook.", ["Hij zat in kamer 12.", "April was er ook."]),
    ("Säg åt dem att han bor i rum 12. April är för tidigt för det här.",
     ["Säg åt dem att han bor i rum 12.", "April är för tidigt för det här."]),
    ("We walked on Main str. Then we left.", ["We walked on Main str.", "Then we left."])])
def test_other_languages_get_no_german_rules(text, pieces):
    rules = script.Rules.of({"line_length": [20, 20]})
    assert [x for _, x in script.segments(text, rules)[0]] == pieces


def test_a_german_story_told_as_ich_is_first_person():
    text = "Ich ging nicht nach Hause. „Komm“, rief sie laut. Das war mir neu."
    rules = script.RULES.for_text(text)
    segs, quoted = script.segments(text)
    assert quoted and script.told_by_i(segs, quoted, rules) and not script.told_by_i(segs, quoted)
    for told in ("Mich fror.", "Mir war kalt.", "Dann ging ich."):
        assert GERMAN.tells_i(told), told
    assert not GERMAN.tells_i("Er ging nach Hause und sah sich um.")


def test_a_pack_sees_only_the_text_around_a_full_stop():
    seen = []

    class Pack:
        @staticmethod
        def joins(before, after):
            seen.append(max(len(before), len(after)))
            return False

    script.sentences("Er ging nach Hause. " * 500, True, script.ABBREVIATIONS, Pack)  # a chapter without quotes is one stretch
    assert seen and max(seen) <= script.JOIN_CONTEXT


def test_book_options_stay_on_top_of_the_language():
    rules = script.Rules.of({"abbreviations": ["Kto."], "first_person": ["icke"]}).for_language("de")
    assert {"kto", "nr", "mr"} <= rules.abbreviations and {"icke", "ich"} <= set(rules.first_person)
    assert rules.for_language("de") == rules
    assert script.RULES.for_language(None) == script.RULES.for_language("en") == script.RULES


def test_the_language_is_no_book_option():
    with pytest.raises(ValueError):
        script.Rules.of({"pack": "de"})


@pytest.mark.parametrize("text, name, offered, label", [
    ("Er ging nicht nach Hause und sie sah ihm nach.", "er", False, "er"),
    ("Du went home, and she watched him leave.", "Er", True, "Anna"),
    ("小杜回家了，她看着他走远。", "er", True, "Anna")])
def test_du_er_and_sie_are_pronouns_in_german_text_only(text, name, offered, label):
    prompts = []

    def ask(prompt, schema, max_tokens=0, **kw):
        prompts.append(prompt)
        return {k: {"name": name, "speaker": "O", "mood": "neutral", "sure": "yes"} for k in schema["properties"]}

    got = script.label_segments([("narr", text), ("quote", "Ja.")], True, ["Du"], alias={name: "Anna"}, first_person=False,
                                reader=ask, rules=script.RULES.for_text(text))
    assert ("=Du" in prompts[0]) is offered and got[1][0] == label


@pytest.mark.parametrize("text, offered", [("Er ging nicht nach Hause, und „Ja“, sagte sie zu ihm.", False),
                                           ('He did not go home. "Yes," she said to him.', True),
                                           ("他没有回家。“好。”她对他说。", True)])
def test_a_voice_named_du_stays_in_the_cast_outside_german(text, offered):
    prompts = []

    def ask(prompt, schema, max_tokens=0, **kw):
        prompts.append(prompt)
        return {k: {"name": "Anna", "speaker": "O", "mood": "neutral", "sure": "yes"} for k in schema["properties"]}

    with mock.patch.object(script.llm, "slots", lambda default=2: 1):
        script.split_text(text, ["Du"], reader=ask)
    assert ("=Du" in prompts[0]) is offered


def test_words_are_added_and_numbers_replace():
    rules = script.Rules.of({"narrators": ["Erzähler"], "abbreviations": ["Hr."], "script_share": 0.5, "line_length": [80, 200], "moods": []})
    assert "erzähler" in rules.narrators and script.RULES.narrators < rules.narrators and "hr" in rules.abbreviations
    assert (rules.script_share, rules.line_length, rules.moods) == (0.5, (80, 200), ())


@pytest.mark.parametrize("bad", [{"x": 1}, {"narrators": "Erzähler"}, {"moods": ["bored"]}, {"quotes": [["a", "b"]]}, {"quotes": [["‹"]]},
                                 {"script_share": 0}, {"script_share": True}, {"script_lines": 0}, {"line_length": [80]}, {"line_length": [1, 200]}])
def test_wrong_options_are_refused(bad):
    with pytest.raises(ValueError):
        script.Rules.of(bad)


def test_a_script_with_its_own_narrator_name_and_share():
    text = "Erzähler: Es regnet.\nAnna: Komm herein.\nDie Tür fällt zu.\nEs ist still."
    assert script.script_rows(text) is None
    lines, _ = script.split_text(text, [], rules={"narrators": ["Erzähler"], "script_share": 0.5})
    assert [x["label"] for x in lines][:2] == ["NARRATOR", "Anna"]


def test_other_quotation_marks_and_first_person_words():
    rules = script.Rules.of({"quotes": [["‹", "›"]], "first_person": ["je"]})
    segs, quoted = script.segments("Elle dit ‹Viens ici.› et sort.", rules)
    assert quoted and ("quote" in [k for k, _ in segs]) and not script.segments("Elle dit ‹Viens ici.› et sort.")[1]
    told = [("narr", "Je marche."), ("narr", "Puis je dors."), ("quote", "Oui.")]
    assert script.told_by_i(told, True, rules) and not script.told_by_i(told, True)


def test_without_moods_the_director_decides_them():
    asked = []

    def ask(prompt, schema, max_tokens=0, **kw):
        asked.append(schema)
        return {k: {"name": "Anna", "speaker": "O", "sure": "yes"} for k in schema["properties"]}

    labels = script.label_segments([("quote", "Come in.")], True, [], reader=ask, rules=script.Rules.of({"moods": []}))
    assert "mood" not in json.dumps(asked[0]) and labels[0][:2] == ("Anna", "auto")


class SavedBookTest(WorkspaceCase):
    def test_options_are_checked_kept_and_taken_back(self):
        path = os.path.join(self.ws, "b.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("Chapter 1\n\nHello there. It rained all day.\n")
        shelf = books.Shelf(self.ws)
        bid = shelf.add(path, "b.txt")["id"]
        self.assertNotIn("script_options", shelf.get(bid))  # a book saved before has none and is read as before
        shelf.update(bid, script_options={"script_share": 0.5, "narrators": ["Erzähler"]})
        with self.assertRaises(ValueError):
            shelf.update(bid, script_options={"script_share": 7})
        self.assertEqual(shelf.get(bid)["script_options"], {"script_share": 0.5, "narrators": ["Erzähler"]})
        self.assertEqual(shelf.update(bid, script_options={"script_share": None})["script_options"], {"narrators": ["Erzähler"]})
