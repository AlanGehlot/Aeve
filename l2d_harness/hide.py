"""Move the corpus out of reach while a model call runs.  hide / show.

WHY THIS EXISTS. Instructions are not a sandbox. A subagent told plainly not to
read the repository did it anyway, and 4 of 19 "correct" answers named a file
its prompt never contained -- with the exact planted line. That turned a
reported 95% into a real 75%. The only reliable control is that the files are
not there.

    python hide.py hide D:\\L2D      # before EVERY model call
    python hide.py show D:\\L2D      # after it returns

Pair it with assemble.prompt_files(), which checks each answer against the files
its own prompt actually printed. Belt and braces: one stops the reading, the
other catches it if the first fails.
"""
import os, shutil, sys, tempfile

MARK = ".hidden_corpus"


def hide(path):
    if not os.path.isdir(path):
        print(f"not a directory (already hidden?): {path}")
        return
    dst = os.path.join(tempfile.gettempdir(), "corpus_" + str(os.getpid()))
    shutil.move(path, dst)
    with open(MARK, "w") as fh:
        fh.write(dst + "\n" + path)
    print(f"hidden -> {dst}")


def show(_path=None):
    if not os.path.isfile(MARK):
        print("nothing hidden")
        return
    dst, path = open(MARK).read().split("\n", 1)
    shutil.move(dst, path)
    os.remove(MARK)
    print(f"restored -> {path}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    arg = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("L2D_REPO", "")
    {"hide": hide, "show": show}.get(cmd, lambda *_: print(__doc__))(arg)
