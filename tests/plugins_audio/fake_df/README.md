A stand-in for the `deepfilternet` package (`df`), for tests/test_enhance_plugin.py: the names the DeepFilterNet 3
plugin's worker uses (df.enhance.init_df, df.enhance.enhance, df.model.ModelParams), laid out as the real package is,
including a df/io.py that cannot be imported (as the real one cannot without an old torchaudio). No model.
