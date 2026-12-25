"""The real module asks git for the package's own commit when the model loads, and so does this one: where there is no
git, that is a FileNotFoundError the library does not expect."""


def get_git_root():
    raise FileNotFoundError(2, "No such file or directory: 'git'")
