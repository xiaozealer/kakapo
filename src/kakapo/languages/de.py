"""German."""
import re

ABBREVIATIONS = frozenset({"nr", "bzw", "ca", "ggf", "vgl", "str", "evtl", "inkl", "bzgl", "sog", "frl", "mio", "mrd", "z.b", "d.h", "u.a",
                           "febr", "feb", "aug", "sept", "septbr", "okt", "nov", "dez", "jahrh", "jh", "bd"})
CAPITALISED_ABBREVIATIONS = frozenset({"Hr", "Fr"})  # Herr, Frau; "hr." is an hour and may end a sentence
# nouns that "23." counts ("am 23. Mai"); compounds count by their last part
ORDINAL_NOUNS = re.compile(
    r"(?:Januar|Jänner|Februar|Feber|März|Merz|April|Mai|Juni|Junius|Juli|Julius|August|September|Septbr|Oktober|October|November|Dezember|December"
    r"|Jan|Feb|Febr|Aug|Sept|Okt|Nov|Dez|Jh|Jahrh|Jahrhunderts?|Jahrtausends?|Jahrzehnts?|Stock|Stockwerk|Etage|Kapitels?|Teil|Band|Akt|Szene|Auflage|Dynastie|Lebensjahre"
    r"|Mal|Male|Klasse|Grad|Bezirks?|Weltkriegs?|\w*(?:[Jj]ahr(?:es)?|[Tt]ag(?:es)?|[Kk]ompa(?:g)?nie|[Bb]ataillons?|[Rr]egiments?|[Dd]ivision|[Aa]rmee(?:korps)?))\b")

_WEEKDAY = re.compile(r"(?:Montag|Dienstag|Donnerstag|Freitag|Samstag|Sonnabend|Sonntag)\b")
_MOST_WEEKDAYS = 5  # a month has no sixth Friday, so "um 12. Montag war frei." ends at the time

PRONOUNS = frozenset({"ich", "mich", "dich", "du", "er", "es", "sie", "mir", "dir", "ihn", "ihm", "ihr", "ihnen", "wir", "uns", "euch"})
FIRST_PERSON = ("ich", "mich", "mir")


def _ordinal(before):
    """The one or two digit number before ends in, when it is not the end of "3,50" or "10:15", else None."""
    return re.search(r"(?<![\w.])(?<!\d[,:])\d{1,2}$", before)


def _counted(before, after):
    """True when before ends in an ordinal and after starts with a noun it counts."""
    number = _ordinal(before)
    return bool(number and ORDINAL_NOUNS.match(after)) and not (_WEEKDAY.match(after) and int(number.group()) > _MOST_WEEKDAYS)


def joins(before, after):
    """True when the full stop between before and after does not end a sentence, where the word alone does not tell:
    "Hr.", "Hauptstr.", "Jan." in "12. Jan." (alone it is a name), and an ordinal before its noun."""
    found = re.search(r"[\w.]+$", before)
    word = found.group() if found else ""
    return bool(word in CAPITALISED_ABBREVIATIONS or len(word) > 3 and word.lower().endswith("str")
                or word == "Jan" and before.endswith(". Jan") and _ordinal(before.removesuffix(". Jan"))
                or _counted(before, after))


_ORDINAL_WORD = r"(?:erst|zweit|dritt|viert|fünft|sechst|siebte|siebent|acht|neunt|zehnt|elft|zwölft|\w+zehnt|\w+(?:zig|ßig)st)e?[rs]"
# "Kapitel Eins", up to ninety-nine; capitalised, as "Teil acht Stunden später" is prose
_CARDINAL_WORD = (r"(?-i:(?=[A-ZÄÖÜ]))(?:eins|zwei|drei|vier|fünf|sechs|sieben|acht|neun|zehn|elf|zwölf|(?:drei|vier|fünf|sech|sieb|acht|neun)zehn"
                  r"|(?:\w+und)?(?:zwanzig|drei(?:ß|ss)ig|vierzig|fünfzig|sechzig|siebzig|achtzig|neunzig))")
_NUMBER = rf"(?:[0-9]+|[ivxlc]+|{_CARDINAL_WORD})(?!\w)"
_NUMBER_FIRST = r"[0-9]+\.\s*"  # "1. Kapitel"
_AMOUNT = r"(?:Prozent|Millionen|Million|Milliarden|Milliarde|Tausend|Euro|Grad)(?!\w)"  # "Teil 3 Prozent" counts, it names nothing
_TITLE = r"(?:\s*[.:–—]|\s+-)\s*\S.{0,30}"  # "Prolog-Programme" is a compound, no title
# A title follows punctuation, or starts with a capital and ends without a full stop: German nouns have capitals, so prose
# ("Teil der Gruppe", "Teil 2 Millionen Euro fehlen.") is no heading
CHAPTER_HEADING = (rf"(?:(?:kapitel|teil)\s+{_NUMBER}|(?:{_ORDINAL_WORD}\s+|{_NUMBER_FIRST})(?:kapitel|teil))"
                   rf"(?:{_TITLE}|\s+(?!{_AMOUNT})(?-i:[A-ZÄÖÜ„»]).{{0,30}}(?<![.,;])|[.:])?"
                   rf"|(?:prolog|epilog|vorwort|einleitung|nachwort)(?:{_TITLE}|[.:])?")
VOLUME_HEADING = rf"teil\s+{_NUMBER}|(?:{_ORDINAL_WORD}\s+|{_NUMBER_FIRST})teil\b"

# Common German words. Left out: words that English or Dutch prose also uses (die, war, man, in, was).
WORDS = frozenset("""
aber auch auf aus bei bitte danke das dass daß dein dem der dich diese diesem diesen dieser dieses dir doch durch
ein eine einem einen einer etwas für gegen geht gibt habe haben hatte heute ich ihm ihn ihnen ihr ihre immer ist jetzt kann kein
keine können mein meine mich mir mit muss möchte nach nein nicht nichts noch nur oder ohne sagte schon sehr seine
sich sie sind sollte uns und über weil wenn wieder wir wird wollte wurde zu zum zur zwischen
""".split())
# Also words or names in Scandinavian, Estonian, Luxembourgish, Romance or English-title text ("dem", "sind", "kann",
# "das", "bei", "La Seine", "Das Kapital"): they count, but never decide without another word.
WEAK_WORDS = frozenset("bei das dem der dir doch ein kann mir mit noch seine sind und".split())
LETTERS = "äöüß"  # names have them too, so they only add to a German word
