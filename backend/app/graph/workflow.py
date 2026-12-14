from time import perf_counter
from typing import Optional
from langgraph.graph import END, StateGraph

from app.graph.nodes import GraphNodes
from app.graph.state import AgentState
from app.graph.trace import TraceStep
from app.observability import capture, event, measured
from app.graph.updates import AnswerUpdate, EscalationUpdate, GuardUpdate, IntentUpdate, RetrievalUpdate
from app.retrieval.parent_expander import AUBankRetriever
from app.retrieval.web_search_tool import AUBankWebFallback
from app.support.clustering import TicketClusterManager


class AUSahayakWorkflow:
    def __init__(
        self,
        retriever: Optional[AUBankRetriever] = None,
        web_fallback: Optional[AUBankWebFallback] = None,
        cluster_manager: Optional[TicketClusterManager] = None,
    ):
        self.nodes = GraphNodes(
            retriever=retriever,
            web_fallback=web_fallback,
            cluster_manager=cluster_manager,
        )
        self.app = self._compile()

    def _compile(self):
        builder = StateGraph(AgentState)

        for name, node, schema in (
            ("input_guard", self.nodes.input_guard_node, GuardUpdate),
            ("classify_turn", self.nodes.classify_turn_node, IntentUpdate),
            ("conversation", self.nodes.conversation_node, AnswerUpdate),
            ("use_cached_answer", self.nodes.cached_answer_node, AnswerUpdate),
            ("retrieve_and_sanitize", self.nodes.retrieve_and_sanitize_node, RetrievalUpdate),
            ("grounded_answer", self.nodes.grounded_answer_node, AnswerUpdate),
            ("diagnostic_question", self.nodes.diagnostic_question_node, AnswerUpdate),
            ("escalate_ticket", self.nodes.escalate_ticket_node, EscalationUpdate),
        ):
            builder.add_node(name, self.traced_node(name, node, schema))

        builder.set_entry_point("input_guard")
        builder.add_conditional_edges(
            "input_guard",
            self.nodes.route_after_guard,
            {
                "blocked": END,
                "proceed": "classify_turn",
                "confirmed_ticket": "escalate_ticket",
            },
        )
        builder.add_conditional_edges(
            "classify_turn",
            self.nodes.route_after_classification,
            {"conversation": "conversation", "cache": "use_cached_answer",
             "retrieve": "retrieve_and_sanitize", "direct": END},
        )
        builder.add_conditional_edges(
            "retrieve_and_sanitize",
            self.nodes.route_after_retrieval,
            {
                "answer_faq": "grounded_answer",
                "ask_diagnostic": "diagnostic_question",
            },
        )
        builder.add_edge("grounded_answer", END)
        builder.add_edge("conversation", END)
        builder.add_edge("use_cached_answer", END)
        builder.add_edge("diagnostic_question", END)
        builder.add_edge("escalate_ticket", END)

        return builder.compile()

    @staticmethod
    def traced_node(name, node, schema):
        def invoke(state: AgentState) -> dict:
            start = perf_counter()
            validated = schema.model_validate(measured("node." + name, node, state))
            update = {key: getattr(validated, key) for key in validated.model_fields_set}
            outcome = update.get("answer_source") or "complete"
            if name == "input_guard":
                outcome = "blocked" if update["guardrail_blocked"] else "allowed"
            elif name == "classify_turn":
                outcome = update["classifier"]
            elif name == "escalate_ticket":
                outcome = "logged"
            event("result." + name, outcome, intent=update.get("intent"),
                  rewritten=bool(update.get("search_query") and update["search_query"] != state.user_query),
                  clarification=update.get("needs_clarification"))
            trace = update.get("trace", state.trace)
            update["trace"] = [*trace, TraceStep(
                stage=name, elapsedMs=round((perf_counter() - start) * 1000, 1), outcome=outcome,
            )]
            return update

        return invoke

    def invoke(self, state: AgentState) -> AgentState:
        capture("request", question=state.user_query)
        raw_result = self.app.invoke(state)
        final = AgentState.model_validate(raw_result)
        capture("final", answer=final.answer, citations=" ".join(c.url for c in final.citations))
        return final
        
