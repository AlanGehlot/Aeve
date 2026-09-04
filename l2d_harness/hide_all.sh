#!/bin/bash
# hide_all.sh hide|show -- move everything a model call must not see out of reach
H=/tmp/.hidden_corpus
case "$1" in
  hide) mkdir -p $H
        [ -d /home/claude/l2d ] && mv /home/claude/l2d $H/l2d
        [ -d /mnt/user-data/uploads/L2D ] && mv /mnt/user-data/uploads/L2D $H/L2D
        [ -d /mnt/user-data/uploads/Aeve/l2d_harness ] && mv /mnt/user-data/uploads/Aeve/l2d_harness $H/l2d_harness
        [ -d /home/claude/work/thinking/l2d_blind ] && mv /home/claude/work/thinking/l2d_blind $H/l2d_blind
        [ -f /home/claude/work/thinking/bug_reports.md ] && mv /home/claude/work/thinking/bug_reports.md $H/bug_reports.md
        ls /home/claude/work/.c2e_web_files_*.pkl >/dev/null 2>&1 && mkdir -p $H/pkl && mv /home/claude/work/.c2e_web_files_*.pkl $H/pkl/
        echo hidden ;;
  show) [ -d $H/l2d ] && mv $H/l2d /home/claude/l2d
        [ -d $H/L2D ] && mv $H/L2D /mnt/user-data/uploads/L2D
        [ -d $H/l2d_harness ] && mv $H/l2d_harness /mnt/user-data/uploads/Aeve/l2d_harness
        [ -d $H/l2d_blind ] && mv $H/l2d_blind /home/claude/work/thinking/l2d_blind
        [ -f $H/bug_reports.md ] && mv $H/bug_reports.md /home/claude/work/thinking/bug_reports.md
        ls $H/pkl/ >/dev/null 2>&1 && mv $H/pkl/.c2e_web_files_*.pkl /home/claude/work/ 2>/dev/null
        echo shown ;;
esac
