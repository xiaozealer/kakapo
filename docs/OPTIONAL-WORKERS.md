# Optional IndexTTS worker

Kakapo runs without IndexTTS. The main checkout and Studio wheel include a descriptor and setup instructions. The executable worker is a separate Python project. A Hugging Face checkpoint alone cannot supply the worker.

## Enable for one session

If you have a trusted copy of the optional package, keep it outside the Studio checkout. Its folder must be named `kakapo-indextts` and contain `pyproject.toml` and `src/vs_indextts/speak_worker.py`. The following example assumes you have already installed Kakapo and the package lives under `~/Downloads/kakapo-plugins`.

Review the package source and [IndexTTS terms](https://github.com/index-tts/index-tts/blob/main/LICENSE) before enabling it. Only point to code you trust. Setup installs the worker as executable code. The package is supplied separately and has no public download link here.

```sh
export KAKAPO_PACKAGES="$HOME/Downloads/kakapo-plugins"
kakapo models
kakapo studio
```

In the new Studio session choose **Models → IndexTTS 2.0 → Set Up**. The CLI equivalent is `kakapo models install indextts-2.0`. Listing the catalogue does not install anything. Setup requires network access for missing dependencies, text helpers and model weights. Setup installs a copy of the worker into an isolated Python environment. Keep the source folder in place for discovery. Rerun `kakapo models env speech` after updating the worker or moving from an older editable install. The Mac and NVIDIA workers have different weight sources and helper requirements. Review those terms separately.

The existing plugin ID `indexteam.indextts2`, model ID `indextts-2.0` and saved speech ID `2.0` are unchanged. The descriptor lives in Studio because only Studio-owned manifests can declare the managed environment, conversion command and downloader. Do not use `plugins add` on the worker source folder.

## Disable

Quit Studio, run `unset KAKAPO_PACKAGES` and restart it. This hides the integration without deleting projects, voices, caches or weights. Choose an installed narrator for new work. Earlier projects that explicitly require this worker may need it again to regenerate audio. Launching the Mac app separately from Finder does not inherit a terminal export.

For maintainers, the [license review](LICENCE_FACTS.md) lists unresolved questions about redistribution of the worker and converted weights. Keep them out of Studio release artifacts.
