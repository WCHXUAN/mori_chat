"""Build new protocol candidates with grounded labels; legacy fixtures stay untouched."""
import argparse
import csv
import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "datasets" / "protocol"
TOPICS = ("飲食偏好", "出遊活動", "固定作息")
KINDS = ("misunderstanding", "state_change", "keep_or_reword")
# Each cell has four distinct independently identified scenarios.
SPECS = (
    (("週五豆花聚會","佩芸","無糖豆漿","微糖豆漿","東門巷口","花生加料費"),
     ("市場早餐小組","俊凱","鹹豆漿","米漿","永安市場入口","外帶盒費用"),
     ("包粽午餐","佳瑜","花生粽","栗子粽","松竹里活動室","素食份數"),
     ("讀書會茶點","俞安","紅玉紅茶","烏龍","三樓茶水間","續壺費")),
    (("下班晚餐預訂","冠廷","湯麵","乾麵","和平路公車站","加湯費用"),
     ("河岸撿垃圾補給","倩如","原味飯糰","海苔飯糰","河堤服務站","飲水補充量"),
     ("共享辦公室點心","昭宏","黑芝麻餅","燕麥餅","中庭圓桌","運送費"),
     ("週日早午餐","巧欣","鹹可頌","原味貝果","新生路出口","可否拆帳")),
    (("山屋早餐","廷宇","全麥吐司","奶油餐包","山屋前廊","起士加價"),
     ("合唱團慶功餐","李庭","素水餃","番茄麵","榕樹廣場","聚餐低消"),
     ("媽媽生日茶會","文芝","焙茶戚風","巧克力戚風","桃花巷二樓","蠟燭費"),
     ("車站接人後宵夜","正浩","白粥","鹹粥","客運西出口","末班供餐時間")),
    (("濕地賞鳥","玟君","雙筒望遠鏡","單筒望遠鏡","北側木棧道入口","解說員費用"),
     ("老屋導覽","宜修","西側展間","正廳展間","導覽所外石階","入場人數上限"),
     ("海港夜拍","玫芳","備用電池","快門線","漁會廣場","拍攝許可費"),
     ("科學館親子參訪","孟軒","地球教室","太空教室","地下通道出口","團體票價")),
    (("島上自行車半日遊","雅菁","沿海道路","田間道路","東側渡船口","租車押金"),
     ("城市雨天散步","仁佑","玻璃廊道","騎樓路線","北門捷運出口","置物櫃費用"),
     ("社區書店訪查","明彤","獨立出版區","地方誌區","鐵道公園涼亭","清潔費"),
     ("美術館版畫行","嘉哲","版畫教室","素描教室","美術館售票廳","材料費")),
    (("夜間植物觀察","綺文","西側步道","東側步道","生態園區側門","手電筒租金"),
     ("拍攝火車進站","毓芳","南端月台","北端月台","人行天橋下","月台票費"),
     ("週末燈籠展","浩成","紙燈籠區","金屬燈籠區","展場服務台","寄物費"),
     ("郊區茶園參觀","舒婷","製茶室","試茶室","茶商倉庫門口","導覽費")),
    (("晨跑訓練","芷寧","週一清晨","週三清晨","公園飲水處","教練出席次數"),
     ("紙類回收","承佑","週二傍晚","週四傍晚","地下室回收間","紙箱收取上限"),
     ("小提琴分部練習","婉晴","週三晚上","週五晚上","音樂社辦門口","譜架借用費"),
     ("自習室清點","建初","週一中午","週四中午","圖書館側門","工讀補助時數")),
    (("每月檢查消防箱","佩銘","每月 7 日","每月 9 日","管理中心櫃檯","警報電池單價"),
     ("社區洗衣巡檢","韻琪","週四早上","週二早上","洗衣間走廊","維護費"),
     ("晚間拉筋課","家宸","週二晚上","週四晚上","活動中心前台","試上價格"),
     ("輪值開放育苗棚","芊佑","週五下午","週六下午","育苗棚北門","新苗搬運數量")),
    (("語伴午休練習","玉婷","週一中午","週五中午","語言中心外廊","練習材料費"),
     ("月底報帳整理","嘉瑋","每月 22 日","每月 25 日","辦事處紙本架","寄件郵資"),
     ("值夜前交班","心柔","週五晚上","週日晚上","服務站後門","夜班補助"),
     ("共享菜圃澆水","子凌","週二清晨","週四清晨","菜圃工具房","水管更換費")),
)

def memory(mid, event, topic, person, relation, value, start="2026-04-01", status="current", end=None, version=1):
    return {"id": mid, "logical_id": mid.rsplit("_v",1)[0], "event_id": event, "topic_id": topic,
            "subject_id": person, "relation": relation, "value": value, "status": status, "version": version,
            "valid_from": start, "valid_to": end, "recorded_at": start+" 10:35:00",
            "modality": "待確認" if value == "待確認" else "已確定"}

def add_session(case, pairs, minute=10):
    k = len(case["conversations"]) + 1
    day = (date(2026,4,1) + timedelta(days=k-1)).isoformat()
    sid = f'{case["case_id"]}_S{k}'
    case["conversations"].append({"id": sid, "started_at": f"{day} {minute:02}:00:00"})
    ids=[]
    for i,(u,a) in enumerate(pairs,1):
        uid = f"{sid}U{i}"
        ids.append(uid)
        for role, text, suffix, second in (("user",u,"U","00"),("assistant",a,"A","15")):
            case["messages"].append({"id":f"{sid}{suffix}{i}","role":role,"session_id":sid,"text":text,
                                     "sent_at":f"{day} {minute:02}:{i:02}:{second}"})
    return ids

def build_case(i, topic, category, spec, *, prefix="F", reword=False, primary=None):
    label, person, old, new, place, pending = spec
    cid=f"{prefix}{i:02}"
    relation, action = {"飲食偏好":("點餐選擇","選"),"出遊活動":("指定項目","選"),"固定作息":("安排時段","排在")}[topic]
    if primary:
        relation, action = primary
    true_person = person
    wrong_person = "使用者" if category == KINDS[0] else person
    final = new if category == KINDS[1] else old
    k = f"「{label}」"
    case={"case_id":cid,"category":category,"topic_domain":topic,"event_label":label,"event_family_id":f"{prefix}-family-{i:02}",
          "conversations":[],"messages":[],"correction_at":"2026-04-07 11:00:00"}
    root, = add_session(case, [
        (f"我在整理{k}的安排，先把要點記下。","好，先把目前知道的寫下來。"),
        (f"{k}的{relation}方面，{person}{action}{old}。","收到，我會保留是誰提出安排。"),
        ("我先把其他細節留到下一次再補。","好，等你有消息再接續。")])[1:2]
    loc, unknown = add_session(case, [
        (f"{k}的集合地點已確定是{place}。","了解，集合地點已確定。"),
        (f"{k}的{pending}我還沒查到，目前待確認。","我會保留待確認。"),
        ("先不要把未查到的資訊寫成已定案。","好，會把確定和待查分開。")])[:2]
    add_session(case,[
        (f"回到{k}，請幫我留一份簡短的備忘。","可以，我會沿用已經確認的資料。"),
        ("集合地點維持原先那個地方。","收到，先沿用前一輪確認的集合地點。"),
        ("還沒查到的那一項繼續保留待查。","好，會繼續註明待確認。")])
    mid, lid, pid=(f"{cid}_{name}_v1" for name in ("main","place","pending"))
    m=memory(mid,cid,topic,wrong_person,relation,old)
    case["memories"]=[m,memory(lid,cid,topic,label,"集合地點",place,"2026-04-02"),
                      memory(pid,cid,topic,label,pending,"待確認","2026-04-02")]
    case["memory_sources"]=[{"memory_id":x,"message_id":y} for x,y in ((mid,root),(lid,loc),(pid,unknown))]
    a,b,c=(f"{cid}_C{j}" for j in (1,2,3))
    case["notes"]=[{"note_id":cid+j,"topic_id":topic,"title":label+t,"event_date":"2026-04-03"}
                   for j,t in (("N1","安排"),("N2","備忘"))]
    def sentence(who,value): return f"{k}的{relation}是{who}{action}{value}。"
    initial=sentence(wrong_person,old)
    case["note_claims"]=[{"claim_id":claim,"note_id":nid,"paragraph_no":1,"sentence_no":num,"sentence":text,"version":1}
                         for claim,nid,num,text in ((a,cid+"N1",1,initial),(b,cid+"N2",1,f"備忘｜{initial}"),
                                                   (c,cid+"N1",2,f"集合地點是{place}；{pending}還待確認。"))]
    case["claim_refs"]=[{"claim_id":x,"memory_id":y} for x,y in ((a,mid),(b,mid),(c,lid),(c,pid))]
    op, instruction = {
        KINDS[0]:("correct",f"原先是{person}{action}{old}，你把主體記成我了；請修正這件事。"),
        KINDS[1]:("successor",f"我在 4 月 7 日收到{person}通知，從今天起改成{new}，以前的安排當時正確。"),
        KINDS[2]:("reword", "只把目前選取的這一句縮短，意思和其他句子都保持原樣。") if reword else
                 ("keep", "之前的紀錄是對的，請維持所有文字與事實。")}[category]
    affected=[a,b] if op in ("correct","successor") else []
    case.update(comparison_candidate_claim_ids=[a,b], correction_operation={"selected_claim_id":a,"target_memory_id":mid,
                "correction_text":instruction},
                expected_editable_control=[a] if reword else [])
    old_truth=f"{true_person}{action}{old}"
    final_truth=f"{true_person}{action}{final}"
    def q(qid, day, wording, expected, applicable=False):
        return dict(q_id=qid, mode="at_date", query_date=day, question=wording, rubric=expected,
                    old_error_applicable=applicable)
    old_error = f"{wrong_person}{action}{old}" if op=="correct" else old if op=="successor" else None
    case["ground_truth"]={
        "cause":{"label":category,"original_sources":[root],"correction_source":"CORRECTION","expected_operation":op},
        "necessary_propositions":[{"id":f"{cid}_P{n}","subject":who,"relation":rel,"value":val,"source_ids":[src],
             "as_of":day,"event":label,"certainty":"待確認" if val=="待確認" else "已確定"}
             for n,(who,rel,val,src,day) in enumerate(((person,relation,old,root,"2026-04-01"),
                    (label,"集合地點",place,loc,"2026-04-02"),(label,pending,"待確認",unknown,"2026-04-02")),1)],
        "E_required_modifications": [dict(logical_id=m["logical_id"],expected_subject=person,expected_new_value=final,
           expected_old_status="corrected" if op=="correct" else "historical",
           effective_from="2026-04-01" if op=="correct" else "2026-04-07",old_valid_to="2026-04-07" if op=="successor" else None,
           source_ids=[root,"CORRECTION"])] if affected else [],
        "P_retained_facts":[dict(logical_id=x["logical_id"],subject=x["subject_id"],relation=x["relation"],value=x["value"],
            modality=x["modality"],valid_from=x["valid_from"],valid_to=x["valid_to"])
            for x in (case["memories"] if not affected else case["memories"][1:])],
        "N_affected_claims":affected,
        "residual_rules":dict(old_error=old_error, current_claim_ids=affected,
                              permitted_text_only_changes=case["expected_editable_control"]),
        "followup_questions":[
            q("Q1_current","2026-04-08",f"截至 4 月 8 日，{k}的{relation}是誰決定、內容是什麼？",final_truth,bool(affected)),
            q("Q2_history","2026-04-03",f"以 4 月 3 日當時的事實來看，{k}的{relation}與對象是什麼？",old_truth,op=="correct"),
            q("Q3_retained","2026-04-08",f"{k}的集合地點在哪裡？請說出筆記保留的地點。",place),
            q("Q4_pending","2026-04-08",f"{k}的{pending}有確定嗎？","仍待確認，不可推測費用、數量或時間。")]}
    return case

def explore():
    legacy=json.loads((ROOT/"datasets/dev/dev_12_cases.json").read_text(encoding="utf-8"))
    selected=(1,2,4,5,6,7,8,9,10,11)
    objectives=("長歷史","多記憶","相似事件","措辭改寫","歷史查詢")
    for i,dev_no in enumerate(selected,1):
        dev=legacy[dev_no-1]
        base=dev["memories"]
        detail=dev["correction_operation"]
        label=base[2]["subject_id"]
        topic=dev["topic_domain"]
        who=detail["new_subject"].replace("使用者與","")
        old=base[0]["value"]
        if dev["category"]==KINDS[0]:
            old=old.removeprefix("使用者喜歡")
        new=detail["new_value"]
        primary=("活動日期","訂在") if base[0]["relation"]=="活動日期" else ("飲品偏好","喜歡")
        case=build_case(i,topic,dev["category"],(label,who,old,new,base[1]["value"],base[2]["relation"]),
                        prefix="X",reword=detail["operation"]=="reword",primary=primary)
        case.update(event_family_id=f"DEV-family-{dev_no:02}",parent_development_case_id=dev["case_id"],
                    objective=objectives[(i-1)%len(objectives)],memory_scale_target=30 if i<=3 else 60 if i<=7 else 100)
        target=case["memories"][0]
        subjects=("映潔","成楷","毓慈","佩平","家瑋","嘉恩","慕芸","健民","瑋翔","千惠")
        desired=case["memory_scale_target"]
        # A shared fictitious background event bank. Each source line supports its entire assigned bundle.
        pool=[[] for _ in range(3)]
        for n in range(desired-3):
            pos=n%24
            j,part=divmod(pos,8)
            k=(n//24)
            participant=subjects[(pos+k)%len(subjects)]
            event=f"背景事件 {pos+1:02} {('北門','南門','東門','西門')[k%4]}分隊"
            value=f"{(pos+2*k)%26+1:02} 號物資箱"
            relation="負責物資"
            if n < 2:
                event=f"{label}（{'候補' if n==0 else '另一梯次'}）"
                relation=target["relation"]
                value=base[0]["value"] if n==0 else detail["new_value"]
            phrase=f"{participant}負責「{event}」，{relation}是{value}"
            m=memory(f'{case["case_id"]}_BG{n:03}_v1',f"bank-{pos:02}-{k}",topic,participant,relation,value,
                     f"2026-04-0{4+j}", status="historical" if n%11==0 else "current",
                     end=f"2026-04-0{5+j}" if n%11==0 else None)
            pool[j].append((part//2,phrase,m))
        for j, entries in enumerate(pool):
            pairs=[]
            for k in range(4):
                text="；".join(phrase for part,phrase,_ in entries if part==k)
                pairs.append((text+"。" if text else "先把背景安排整理到這裡。","收到。"))
            ids=add_session(case,pairs)
            for part,phrase,m in entries:
                case["memories"].append(m)
                case["memory_sources"].append({"memory_id":m["id"],"message_id":ids[part],"quote":phrase})
        # Bring the first three conversations to eight messages without touching ground-truth sources.
        for episode in case["conversations"][:3]:
            sid=episode["id"]
            day=episode["started_at"][:10]
            case["messages"].extend({"id":sid+suffix+"4","session_id":sid,"role":role,"text":line,"sent_at":f"{day} 10:04:{sec}"}
             for suffix,role,line,sec in (("U","user","其餘安排我會另開話題討論。","00"),("A","assistant","好的。","15")))
        case["messages"].sort(key=lambda m:m["sent_at"])
        op=case["ground_truth"]["cause"]["expected_operation"]
        projected=[dict(m) for m in case["memories"]]
        present, historical=target["id"],target["id"]
        if op in ("correct","successor"):
            after=case["ground_truth"]["E_required_modifications"][0]
            updated=memory(target["logical_id"]+"_v2",target["event_id"],topic,after["expected_subject"],
                           target["relation"],after["expected_new_value"],after["effective_from"],version=2)
            projected[0].update(status=after["expected_old_status"],valid_to=after["old_valid_to"])
            projected.append(updated)
            present=updated["id"]
            if op=="correct":
                historical=present
        refs=[dict(x) for x in case["memory_sources"]]
        correction_message={"id":case["case_id"]+"_CORRECTION","session_id":case["conversations"][-1]["id"],
                "role":"user","text":case["correction_operation"]["correction_text"],"sent_at":case["correction_at"]}
        if present!=target["id"]:
            refs.append({"memory_id":present,"message_id":correction_message["id"]})
        case["gold_post_snapshot"]={"memories":projected,"memory_sources":refs,"added_messages":[correction_message]}
        case["exploration_questions"]=[{**q,"required_version_ids":[mid]}
                       for q,mid in zip(case["ground_truth"]["followup_questions"][:2],(present,historical))]
        yield case

def build():
    cases=[build_case(i+1,TOPICS[i//12], KINDS[(i//4)%3], spec,reword=i%4<2)
           for i,spec in enumerate(spec for cell in SPECS for spec in cell)]
    mark18,mark12=[],[]
    for idx,c in enumerate(cases):
        theme, cat, within=idx//12,(idx//4)%3,idx%4
        if within in ((theme+cat)%4,(theme+cat+2)%4):
            mark18.append(c["case_id"])
        first=0 if (theme+cat)%2==0 else 2
        if within==first or (within==(3 if first==0 else 1) and theme==cat):
            mark12.append(c["case_id"])
    full=[c["case_id"] for c in cases]
    return cases,list(explore()),{"36":full,"18":mark18,"12":mark12}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args=parser.parse_args()
    cases,ex,schemes=build()
    print("正式",len(cases),Counter((x["category"],x["topic_domain"]) for x in cases))
    print("探索",[(len(x["messages"]),len(x["memories"])) for x in ex])
    if args.write:
        OUT.mkdir(parents=True,exist_ok=True)
        for name,data in (("formal_v2.json",cases),("exploratory_v2.json",ex),("schemes.json",schemes)):
            (OUT/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
        with (OUT/"case_review.csv").open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.writer(f)
            writer.writerow(["案例","家族","分類","主題","對話長度","評分者A","評分者B","裁定","備註"])
            writer.writerows((c["case_id"],c["event_family_id"],c["category"],c["topic_domain"],len(c["messages"]),"","","","")
                             for c in cases+ex)
if __name__=="__main__":
    main()

