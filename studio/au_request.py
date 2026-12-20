from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, StrInput
from lfx.schema.message import Message


class AURequest(Component):
    display_name = "AU Sahayak"
    description = "Search the isolated AU V3 index with a public test question. Use synthetic data only."
    icon = "Search"
    name = "AURequest"
    inputs = [
        MessageTextInput(name="input_value",display_name="Public question",required=True),
        StrInput(name="page_key",display_name="Page key",value="home"),
        StrInput(name="previous",display_name="Previous question",value="",advanced=True)]
    outputs = [Output(display_name="Retrieval result",name="message",method="run_au")]

    async def run_au(self) -> Message:
        import httpx
        import json
        import os
        async with httpx.AsyncClient(timeout=100,trust_env=False) as http:
            r=await http.post("http://host.docker.internal:8003/lab/run",
                headers={"X-AU-Flow":os.environ["AU_FLOW_TOKEN"]},
                json={"question":self.input_value,"page_key":self.page_key or "home",
                      "previous":self.previous or "","session":str(getattr(self,"session_id","") or "")[:128]})
            if r.status_code!=200:
                raise ValueError(f"V3 search returned HTTP {r.status_code}. Use a public test question and a valid page key.")
            data=r.json()
        self.status=data["trace_id"]
        return Message(text=json.dumps(data,ensure_ascii=False))
