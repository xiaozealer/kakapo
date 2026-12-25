"""`kakapo <command> [options]`: one entry point for every step. Each command is a module with a main(argv) function;
it is imported only when used, because the steps need different (heavy) libraries and some run in their own environment."""
import importlib
import os
import subprocess
import sys

from kakapo import __version__, portable

COMMANDS = {
    # build the voice bank from audio
    "ingest": ("kakapo.pipeline.ingest", "speech recognition + per-sentence voice embeddings for new episodes"),
    "tag": ("kakapo.pipeline.tag", "LLM speaker tagging of the transcripts (cast discovery, alias merging)"),
    "diarize": ("kakapo.pipeline.diarize", "speaker labels by voice (Nemotron), instead of tag, for conversations"),
    "voices": ("kakapo.pipeline.voices", "discover the voices and choose the audio to clean"),
    "separate": ("kakapo.pipeline.separate", "remove background music from the chosen turns"),
    "bank": ("kakapo.pipeline.bank", "check the cleaned clips and build the voice bank"),
    "moods": ("kakapo.pipeline.moods", "mood label per bank clip, relative to the voice's usual delivery"),
    "quality": ("kakapo.pipeline.quality", "recording-quality score per bank clip"),
    "delivery": ("kakapo.pipeline.delivery", "pace, pitch, loudness and story context per bank clip"),
    "lexicon": ("kakapo.pipeline.lexicon", "how the narrator says names that are written differently"),
    "cards": ("kakapo.casting.cards", "voice cards: describe each bank voice for automatic casting"),
    "design": ("kakapo.casting.design", "design a voice for a character from a description (Breeze TTS 2), when no voice fits"),
    "addvoice": ("kakapo.pipeline.addvoice", "add a voice from your own recordings of one speaker (also the studio's upload)"),
    "buildbank": ("kakapo.pipeline.buildbank", "audiobook recordings -> a new voice bank, every step in one go (also in the studio)"),
    "speakers": ("kakapo.pipeline.speakers", "find the speakers of a recording, for a voice per speaker (the studio's several-speakers upload)"),
    # speak new text
    "speak": ("kakapo.tools.speak", "text file -> audio, fully automatic (split, cast, direct, generate, join)"),
    "cast": ("kakapo.casting.cast", "cast the characters of a new text to bank voices"),
    "direct": ("kakapo.director", "decide how each line is spoken and pick its delivery clip"),
    "render": ("kakapo.tools.render_lines", "render lines of a saved line list to audio"),
    "studio": ("kakapo.studio.server", "the web app"),
    "mcp": ("kakapo.mcp_server", "the running studio as tools for an outside agent (Model Context Protocol over stdio)"),
    "mcp-audio": ("kakapo.agent_tools", "the studio's operations as audio tools for an outside agent (Model Context Protocol over stdio; no studio needed)"),
    "app": ("kakapo.desktop", "the studio in a window of its own (Linux; on a Mac, Kakapo.app does this)"),
    "models": ("kakapo.models", "list, download and set up the models (the studio's Models sheet does the same)"),
    "plugins": ("kakapo.runtime.plugins_cli", "list, check, add, try and remove plugins (a model packaged with a plugin.toml)"),
    "steps": ("kakapo.services.steps", "which plugin answers each of the studio's own steps; --set one, --try it on a file"),
    # tools
    "arena": ("kakapo.arena", "rank the speech models on fixed scenes by whether each line came out as directed (a prototype)"),
    "compare": ("kakapo.tools.compare_page", "side-by-side listening page for several renders"),
    "probe": ("kakapo.tools.probe_refs", "pick each voice's speaker clip by test synthesis"),
    "serve": ("kakapo.tools.serve", "no-cache static server for the progress and listening pages"),
    "feedback": ("kakapo.feedback", "the record of takes made in the studio and which were kept (on this computer only)"),
    "mark": ("kakapo.marking", "the AI mark an exported audio file carries in its metadata (what was written, read back)"),
}


def _worker_commands():
    """Only shipped plugins can contribute CLI aliases. Always run them in their own environment."""
    from kakapo import models

    for plugin in models._bundled()[0].plugins():
        if plugin.variant:
            for name, module in plugin.manifest.catalogue.get("commands", {}).items():
                if name not in COMMANDS:
                    yield name, (plugin, module)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if sys.platform == "win32":
        # Python 3.13 on Windows otherwise reads and writes text in the system's code page: a Chinese title is lost
        # or fails half-way. The mode is fixed when Python starts, so it can only be asked for here.
        if not sys.flags.utf8_mode:
            print("Kakapo needs Python's UTF-8 mode on Windows: start it with python -X utf8 -m kakapo, or set PYTHONUTF8=1.", file=sys.stderr)
            return 2
        os.environ["PYTHONUTF8"] = "1"  # -X is not passed on; every step and worker started from here needs it too
        portable.windows_tool_path()
        portable.windows_certificates()
    if not argv or argv[0] in ("-h", "--help"):
        width = max(map(len, COMMANDS))
        print(f"kakapo {__version__}\n\nusage: kakapo <command> [options]   (kakapo <command> --help for its options)\n\n"
              "Most people need only these two:\n"
              "  kakapo studio    the web app: start it, then open http://localhost:8770 (every step is there)\n"
              "  kakapo models    which models are installed and which fit this computer\n\n"
              "All commands:")
        for name, (_, about) in COMMANDS.items():
            print(f"  {name:<{width}}  {about}")
        for name, (plugin, _) in _worker_commands():
            print(f"  {name:<{width}}  {plugin.name} worker command")
        return 0
    if argv[0] in ("-V", "--version"):
        print(__version__)
        return 0
    if argv[0] not in COMMANDS:
        worker = dict(_worker_commands()).get(argv[0])
        if worker:
            from kakapo import config
            from kakapo.runtime import setup

            plugin, module = worker
            if not setup.env_ready(plugin) or not setup.package_ready(plugin):
                print(f"Set up {plugin.name} under Models first.", file=sys.stderr)
                return 1
            return subprocess.call([setup.env_python(plugin), "-m", module, *argv[1:]], env=config.child_env())
        print(f"unknown command {argv[0]!r}; run `kakapo --help`", file=sys.stderr)
        return 2
    from kakapo import config

    config.use_models_dir()  # before a command's libraries are imported: they read where to download when they load
    if argv[0] in ("models", "plugins"):
        config.ensure_ffmpeg()  # some libraries refuse to download a model where there is none; the studio does this itself
    name = COMMANDS[argv[0]][0]
    module = importlib.import_module(name)
    sys.argv = [f"kakapo {argv[0]}"] + argv[1:]  # so argparse prints the right program name
    return module.main(argv[1:]) or 0


if __name__ == "__main__":
    sys.exit(main())
