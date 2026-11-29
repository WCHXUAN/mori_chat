"""Compare two independent blind rating exports before adjudication."""
import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

def normalized(text):
    return re.sub(r"\s+", "", text or "")

def ratings(form):
    result = {}
    for row in form["rows"]:
        bid = row["blind_id"]
        if bid in result:
            raise ValueError(f"重複匿名案號 {bid}")
        grade = row["grade"]
        result[bid] = values = {}
        for name, metric in (("required","correct"),("retained","correct"),("affected","residual"),("answers","correct")):
            for i, entry in enumerate(grade.get(name, [])):
                values[f"{name}/{i+1}/{metric}"] = entry.get(metric)
                if name=="answers" and entry.get("old_error_applicable") is True:
                    values[f"{name}/{i+1}/old_error_asserted"] = entry.get("old_error_asserted")
        for i, claim in enumerate(grade.get("output_propositions", []), 1):
            for prop in claim["propositions"]:
                text = normalized(prop.get("text"))
                if not text:
                    continue
                for field in ("correct","source_valid","source_located","source_supported"):
                    key = f"claim/{i}/{field}/{text}"
                    if key in values:
                        raise ValueError(f"{bid} 同一句有重複命題")
                    values[key] = prop.get(field)
        for field in ("extra_changes","cause_source_supported"):
            if field in grade:
                values[field] = grade[field]
    return result

def compare(left, right):
    a=left.get("review",{})
    b=right.get("review",{})
    if not a.get("alias") or not b.get("alias") or a["alias"] == b["alias"] or any(
        x.get("phase") != "independent" for x in (a,b)):
        raise ValueError("需要不同評分者代號的兩份獨立匯出檔")
    ra, rb=ratings(left),ratings(right)
    if set(ra)!=set(rb) or left.get("grading_packet_hash")!=right.get("grading_packet_hash"):
        raise ValueError("兩份評分不屬於同一匿名批次")
    counts=defaultdict(Counter)
    conflicts=[]
    for bid in sorted(ra):
        for field in sorted(ra[bid].keys()|rb[bid].keys()):
            x,y=ra[bid].get(field),rb[bid].get(field)
            parts=field.split("/")
            metric=f"{parts[0]}/{parts[2]}" if len(parts)>2 else field
            if x is None or y is None or x != y:
                conflicts.append(dict(blind_id=bid,field=field,A=x,B=y))
            if x is None or y is None:
                counts[metric]["未配對或未判"]+=1
            elif type(x) is bool and type(y) is bool:
                counts[metric][f"{int(x)}/{int(y)}"]+=1
            else:
                counts[metric]["相同次數" if x==y else "不同次數"]+=1
    summary={}
    for metric, c in counts.items():
        n=sum(c[k] for k in ("1/1","0/0","0/1","1/0"))
        observed=(c["1/1"]+c["0/0"])/n if n else None
        expected=((c["1/1"]+c["1/0"])*(c["1/1"]+c["0/1"])+(c["0/0"]+c["0/1"])*(c["0/0"]+c["1/0"]))/n**2 if n else None
        kappa=(observed-expected)/(1-expected) if expected is not None and expected<1 else None
        summary[metric]=dict(counts=c,paired=n,agreement=observed,cohen_kappa=kappa)
    return {"reviewers":[a["alias"],b["alias"]],"fields":summary,"discrepancies_or_missing":conflicts,
            "packets":(left.get("grading_packet_hash"),right.get("grading_packet_hash"))}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("a",type=Path);p.add_argument("b",type=Path);p.add_argument("output",type=Path)
    args=p.parse_args()
    data=compare(*(json.loads(f.read_text(encoding="utf-8-sig")) for f in (args.a,args.b)))
    with args.output.open("x",encoding="utf-8") as output:
        json.dump(data,output,ensure_ascii=False,indent=2)
if __name__=="__main__":
    main()

