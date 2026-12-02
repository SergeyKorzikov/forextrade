"""Export private local journal to CSV. python export_journal.py --data-dir data"""
import argparse
import csv
import json
from pathlib import Path
import sqlite3

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--data-dir",default=str(Path(__file__).parent/"data"))
    parser.add_argument("--output",default="journal-export")
    args=parser.parse_args()
    path=(Path(args.data_dir)/"ledger.sqlite").resolve()
    if not path.is_file():
        parser.error("Journal has not been created yet")
    db=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)
    out=Path(args.output);out.mkdir(parents=True,exist_ok=True)
    for table in ("commands","deals","events"):
        cursor=db.execute("SELECT * FROM "+table)
        with (out/(table+".csv")).open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.writer(f)
            writer.writerow([c[0] for c in cursor.description])
            writer.writerows(cursor)
    db.close()
    print(str(out.resolve()))

if __name__=="__main__":main()
