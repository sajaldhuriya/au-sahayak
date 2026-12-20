from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output
from lfx.schema.message import Message


class AUFormat(Component):
    display_name="Evidence and timings"
    description="Show citations, selected parent scores, durations and the Langfuse trace."
    icon="ListChecks"
    name="AUFormat"
    inputs=[MessageTextInput(name="input_value",display_name="Retrieval result",required=True)]
    outputs=[Output(display_name="Answer",name="message",method="format_result")]

    def format_result(self) -> Message:
        import json
        data=json.loads(self.input_value)
        pre="http://127.0.0.1:3000/project/au-v3/traces/"
        lines=[data["answer"],"",*data["sources"],"",f"**Search**  {data['query']}","",
               "**Selected sources**"]
        for row in data["parents"]:
            lines.append(f"- {row['title']} ({row['score']:.2f})")
        lines.extend(["","**Timing**"])
        for step in data["stages"]:
            lines.append(f"- {step['name']} · {step['ms']:.1f} ms")
        lines.extend(["",f"[Open Langfuse trace]({pre}{data['trace_id']})"])
        self.status=data["trace_id"]
        return Message(text="\n".join(lines))
