"""One module per language: what Studio takes for granted about a text in it, beside the built-in English and Chinese
rules. A module holds

    ABBREVIATIONS, PRONOUNS, FIRST_PERSON  lower-case words added to script.Rules
    joins(before, after)                   True when the full stop between the two does not end a sentence
    CHAPTER_HEADING, VOLUME_HEADING        alternatives added to ebook.HEADING and ebook.VOLUME
    WORDS, WEAK_WORDS, LETTERS             what language.detect scores

To add a language, write its module and name it in PACKS.
"""
from kakapo.languages import de

PACKS = {"de": de}  # language code -> its module
