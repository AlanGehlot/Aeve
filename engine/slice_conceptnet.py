"""Cut conceptnet-assertions-5.7.0.csv.gz down to English<->English edges.

The full dump is 475 MB and the device-staging cap is 400 MB, so it cannot be
sent up whole. English-to-English is the only part this project can use: the
other ~280 languages are dead weight for matching an English bug report against
English identifiers.

Run it from anywhere:   python slice_conceptnet.py
Then tell Claude the output path.

Format reminder (tab-separated, 5 fields):
    /a/[/r/RelatedTo/,/c/en/bot/,/c/en/robot/]   /r/RelatedTo   /c/en/bot   /c/en/robot   {"weight": 2.0}
"""
import gzip
import os
import time

SRC = r"D:\Aeve\conceptnet-assertions-5.7.0.csv.gz"
DST = r"D:\Aeve\conceptnet-en.csv.gz"

def main():
    if not os.path.isfile(SRC):
        raise SystemExit(f"not found: {SRC}")
    t0 = time.time()
    n = kept = 0
    with gzip.open(SRC, "rt", encoding="utf-8", errors="replace") as f, \
         gzip.open(DST, "wt", encoding="utf-8", compresslevel=6) as o:
        for line in f:
            n += 1
            p = line.split("\t")
            #: BOTH ENDS MUST BE ENGLISH. Keeping edges with one English end
            #: drags in the whole multilingual graph through a single hop.
            if len(p) > 3 and p[2].startswith("/c/en/") and p[3].startswith("/c/en/"):
                o.write(line)
                kept += 1
            if n % 2_000_000 == 0:
                print(f"  {n:,} read, {kept:,} kept, {time.time()-t0:.0f}s", flush=True)
    mb = os.path.getsize(DST) / 1e6
    print(f"\ndone: {n:,} edges read, {kept:,} kept -> {DST}  ({mb:.0f} MB, "
          f"{time.time()-t0:.0f}s)")
    if mb > 400:
        print("STILL OVER 400 MB -- tell Claude and it will send a splitter instead.")

if __name__ == "__main__":
    main()
