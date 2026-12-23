"""A scripted chat model for the scene reading. Studio reads no sound from the words, so a test names them."""
import json


def reader(sounds, *, colors=None, location="room"):
    """sounds maps a narration line's exact text to (sound, quote) or (sound, quote, count).

    Answers the cue reading and its second check for those lines only; every other line has no sound.
    """
    def entry(text):
        sound, quote, *count = sounds.get(text, ("none", ""))
        return dict(sound=sound, air="normal", quote=quote, count=count[0] if count else 1)

    def ask(prompt, schema, **_):
        data = json.loads(prompt.rsplit("\n", 1)[1])
        fields = schema["properties"]
        if "cues" in fields:
            rows = data["passage"]
            return dict(location=location, cues={k: entry(rows[int(k) - 1]["text"]) for k in fields["cues"]["properties"]})
        if "events" in fields:
            return dict(events={k: entry(data[k]["line"])["sound"] for k in fields["events"]["properties"]})
        if "colors" in fields and colors:
            return dict(colors={k: colors for k in fields["colors"]["properties"]})
        return {}

    return ask
