"""Construct a native Langflow graph from the installed runtime's component definitions."""
from pathlib import Path
from copy import deepcopy
import json
import httpx
from dotenv import dotenv_values

ROOT=Path(__file__).resolve().parents[1]
studio=ROOT/"studio"
title="AU Sahayak • V3"

def login():
    env=dotenv_values(ROOT/".env.observability")
    c=httpx.Client(base_url="http://127.0.0.1:7860",timeout=100,trust_env=False)
    r=c.post("/api/v1/login",data={"username":env["LANGFLOW_SUPERUSER"],"password":env["LANGFLOW_SUPERUSER_PASSWORD"]})
    r.raise_for_status()
    c.headers["Authorization"]="Bearer "+r.json()["access_token"]
    return c

def build(templates):
    nodes=[]
    edges=[]
    for idx,(name,source,method,display) in enumerate([
            ("ChatInput",None,None,None),("AURequest","au_request.py","run_au","AU Sahayak"),
            ("AUFormat","au_format.py","format_result","Evidence and timings"),("ChatOutput",None,None,None)]):
        node=deepcopy(templates['CustomComponent' if source else name])
        if source:
            node.update(display_name=display,base_classes=["Message"],description="Local AU V3. Use only synthetic, public test questions.",
                        edited=True,icon="Search" if idx==1 else "ListChecks")
            template=node["template"]
            template["code"]["value"]=(studio/source).read_text(encoding="utf8")
            template["input_value"].update(value="",required=True,display_name="Public question" if idx==1 else "Retrieval result")
            if idx==1:
                for key,default in [("page_key","home"),("previous","")]:
                    template[key]={**template["input_value"],"_input_type":"StrInput","input_types":[],
                                    "required":False,"name":key,"display_name":key.replace("_"," ").title(),
                                    "value":default,"advanced":key=="previous","tool_mode":False}
                node["field_order"]=["input_value","page_key","previous"]
            node["outputs"]=[{**node["outputs"][0],"types":["Message"],"name":"message","method":method,
                              "selected":"Message","display_name":"Result","cache":False}]
        else:
            node["template"]["should_store_message"]["value"]=False
        uid=name+"-auv3"+str(idx)
        record=dict(id=uid,type="genericNode",position=dict(x=idx*410,y=120),
                    data=dict(id=uid,type=name,node=node,showNode=True,output_types=[],selected_output="message"))
        if nodes:
            prev=nodes[-1]["id"]
            sh=dict(dataType=nodes[-1]["data"]["type"],id=prev,name="message",output_types=["Message"])
            th=dict(fieldName="input_value",id=uid,inputTypes=node["template"]["input_value"]["input_types"],
                    type=node["template"]["input_value"]["type"])
            def handle(v):return json.dumps(v,separators=(",",":")).replace('"',"œ")
            edges.append(dict(id=f"edge-au-{idx}",source=prev,target=uid,sourceHandle=handle(sh),targetHandle=handle(th),
                              data=dict(sourceHandle=sh,targetHandle=th)))
        nodes.append(record)
    return dict(name=title,description="Public test questions only. Use the V3 backend, inspect sources and open the shared trace ID.",
                data=dict(nodes=nodes,edges=edges,viewport=dict(x=30,y=20,zoom=0.72)),is_component=False)

def install():
    c=login()
    data=c.get("/api/v1/all").raise_for_status().json()
    if isinstance(data,str):data=json.loads(data)
    templates={name:v for group in data.values() if isinstance(group,dict) for name,v in group.items()
               if name in ("ChatInput","ChatOutput","CustomComponent")}
    flow=build(templates)
    path=studio/"AU-Sahayak-V3.json"
    path.write_text(json.dumps(flow,ensure_ascii=False,indent=2),encoding="utf8")
    existing=c.get("/api/v1/flows/",params={"remove_example_flows":True}).raise_for_status().json()
    if isinstance(existing,dict):existing=existing["items"]
    hit=next((r for r in existing if r["name"]==title),None)
    if hit:
        (ROOT/'run-logs/flow-id.txt').write_text(hit["id"])
        print("Existing studio flow",hit["id"])
        return hit["id"]
    r=c.post("/api/v1/flows/",json=flow)
    r.raise_for_status()
    uid=r.json()["id"]
    print("Created studio flow",uid)
    (ROOT/'run-logs/flow-id.txt').write_text(uid)
    return uid

if __name__=="__main__":install()
