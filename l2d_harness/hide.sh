# The repo is unreachable while any model call runs. Instructions are not a
# sandbox: a subagent told not to read it did so anyway, and four "correct"
# answers named a file its prompt never contained.
case "$1" in
  hide)   [ -d repo ] && mv repo /tmp/.corpus_$$ && echo /tmp/.corpus_$$ > .hidden ;;
  show)   [ -f .hidden ] && mv "$(cat .hidden)" repo && rm -f .hidden ;;
esac
