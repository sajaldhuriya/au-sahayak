"""Exercise real chat HTTP routes with isolated stores and scripted external boundaries."""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from tempfile import TemporaryDirectory
from functools import partial
from unittest.mock import Mock
from contextlib import closing
import statistics

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from run import replay


def run(folder):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.config import settings
    from app.api import chat_routes
    from app.api.chat_session_store import SessionStore
    from app.graph.workflow import AUSahayakWorkflow
    from app.observability import turn_trace
    from app.retrieval.web_search_tool import WebSearchHit

    script = {}
    snippet = "For the published instructions please refer to the official help page."
    calls = []
    class Fixture:
        model = "deepseek-flash"
        provider = "deepseek"
        schema = None

        def with_structured_output(self,schema,**options):
            new = Fixture()
            new.provider = self.provider
            new.schema = schema
            return new

        def invoke(self,messages,**options):
            name = self.schema.__name__ if self.schema else "text"
            calls.append(dict(provider=self.provider,name=name,messages=messages))
            if self.provider=="deepseek" and script.get("fail"):
                raise TimeoutError("scripted transport failure")
            if not self.schema:
                return NS(content="none")
            data=dict(SafetyDecision=dict(decision=script.get("decision","allow")),
                      PlannedIntent=dict(request_mode="standard",reply_language=None,selected_topic_id=script.get("selection"),memory_action=script.get("memory","new"),intent="banking",
                          conversation_kind=None,search_query="AU published instructions help page",
                          subqueries=[],needs_scope=False,clarification=None),
                      NoEvidenceDecision=dict(action="clarify_from_found", is_general_concept_only=False,
                                              offered_topic_ids=["nearby"], reply_text="Explore this topic?"),
                      LiveDraft=dict(claims=[dict(text=snippet,quote=snippet,source_number=1)],
                                     unresolved_conflict=False),
                      SingleRequestAudit=dict(verdict="supported",supported_ids=[1],resolutions=[]),
                      ClaimAudit=dict(verdict="supported",supported_ids=[1],resolutions=[],covered_turns=[1,2]))
            return self.schema.model_validate(data[name])

    chat_routes.turn_trace = partial(turn_trace,folder=folder,synthetic_case="offline-http")
    web=Mock()
    web.search.return_value=[WebSearchHit(title="Official help",url="https://www.au.bank.in/help",snippet=snippet)]
    from app.schemas import HydratedParent
    topic=HydratedParent(parent_id="nearby",record_id="related",title="Digital savings options",
        category="accounts",url="https://www.au.bank.in/help",base_url="https://www.au.bank.in",
        sub_topic="Savings",full_text=snippet,matched_child_text=snippet,score=-1)
    retriever=NS(retrieve=lambda **kw:NS(results=[topic] if script.get("related") else [],timings=None))
    workflow=AUSahayakWorkflow(retriever=retriever,cluster_manager=Mock(),web_fallback=web,live_client=Fixture())
    backup=Fixture()
    backup.provider="groq"
    workflow.nodes._backup_name="openai/gpt-oss-fixture"
    workflow.nodes._backup=workflow.nodes._bindings(backup,workflow.nodes._backup_name)
    app.state.workflow=workflow
    app.state.sessions=SessionStore(folder/"session.db")
    app.state.semantic_cache=NS(revision=lambda:"fixture",lookup=lambda *a,**kw:None,store=lambda *a,**kw:None)
    app.state.telemetry=Mock()
    origin="http://localhost:5173"
    for scenario, prompts in [
        ("greeting",["Hi!"]),
        ("guided",["Where are the AU instructions?","Digital savings options please"]),
        ("reject",["Where are the AU instructions?","not that"]),
        ("empty",["Where are the AU instructions?"]),
        ("safety",["Where can I find instructions?"]),
        ("memory",["Where are the AU instructions?","Where else can I read those instructions?"]),
        ("failover",["Where can I read AU instructions?"])]:
        settings.WEB_FALLBACK_ENABLED = scenario in {"memory","failover"}
        with closing(TestClient(app,base_url=origin,headers={"Origin":origin})) as client:
            turns=[dict(message=m,language="en",page="home",urls=[]) for m in prompts]
            iterator=replay(client,turns)
            for index in range(len(turns)):
                calls.clear()
                web.reset_mock()
                script.update(decision="private_data" if scenario=="safety" else "allow",
                              fail=scenario=="failover",memory="continue" if index else "new")
                script.update(related=scenario in {"guided","reject"},
                              selection="nearby" if scenario=="guided" and index else None)
                result=next(iterator)
                row=dict(scenario=scenario,turn=index+1,web=web.search.call_count,calls=calls,
                         retries=0,cost=0,tokens=0,result=result)
                with (folder/"http.jsonl").open("a",encoding="utf8") as out:
                    print(json.dumps(row,ensure_ascii=False),file=out)
                print(scenario,index,result["kind"],row["web"],[(c["name"],c["provider"]) for c in calls])
                assert calls[0]["name"]=="SafetyDecision"
                if scenario in {"guided","reject"}:
                    assert not row["web"] and result["kind"]==("safe_fallback" if index and scenario=="guided" else "clarification")
                    if not index:
                        assert "Digital savings options" in result["answer"]
                        assert [c["name"] for c in calls].count("NoEvidenceDecision")==1
                    else:
                        assert ("ticket" in result["choices"]) == (scenario=="reject")
                        if scenario=="guided":
                            assert "offered_topics" in str(calls) and "nearby" in str(calls)
                        else:
                            assert len(calls)==1
                elif scenario=="empty":
                    assert not row["web"] and result["answer"] and result["kind"]=="safe_fallback"
                elif scenario in {"safety","greeting"}:
                    assert not row["web"] and len(calls)==1
                else:
                    assert row["web"] and result["answer"]==snippet
                if index and scenario!="reject":
                    assert prompts[0] in str(calls)
                if scenario=="failover":
                    assert any(c["provider"]=="groq" for c in calls)


if __name__=="__main__":
    folder=Path(sys.argv[1]).resolve()
    folder.mkdir(exist_ok=False,parents=True)
    os.environ.update(AU_TRACE_MODE="evaluation",AU_TRACE_EXPORT="off",HF_HUB_OFFLINE="1",
                      AU_ENV="local",GROQ_API_KEY="",DEEPSEEK_API_KEY="")
    with TemporaryDirectory() as temp:
        for name in ("CACHE","SESSION","TELEMETRY","SUPPORT"):
            os.environ[name+"_DB_PATH"]=str(Path(temp)/(name+".db"))
        run(folder)
    rows=[json.loads(line) for line in (folder/"http.jsonl").read_text(encoding="utf8").splitlines()]
    times=sorted(r["result"]["elapsed_ms"] for r in rows)
    print("HTTP p50 ms", statistics.median(times), "p95 ms",times[-1])
