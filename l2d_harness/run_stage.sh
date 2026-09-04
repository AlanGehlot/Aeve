#!/bin/bash
# run_stage.sh <stage> [KNOBS_JSON] [FUNC_P]  -- stage c configuration + extras
export L2D_REPO=/home/claude/l2d/repo SWE_KEEP_DIRS=1 SWE_LLM=1 SWE_EXPAND=1 SWE_EXPAND_SYN=0
export SWE_STAGE=$1 SWE_KNOBS=${2:-{\}} SWE_FUNC_P=${3:-0}
cd /home/claude/l2d && rm -rf $1 && timeout 1200 python3 drive.py > /tmp/drive_$1.log 2>&1; python3 score_l2d.py $1
