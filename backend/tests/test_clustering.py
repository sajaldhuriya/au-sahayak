from array import array

from app.support.clustering import TicketClusterManager
from app.support.models import EscalationPayload


class FixtureEmbeddings:
    def embed(self, texts):
        for text in texts:
            yield array("f", [0, 1] if "unrelated" in text else [1, 0])


def test_similar_reports_share_a_cluster_and_distinct_reports_do_not(tmp_path):
    manager = TicketClusterManager(db_path=tmp_path / "tickets.db", dense_model=FixtureEmbeddings())

    def report(session, issue):
        return manager.record_escalation(
            EscalationPayload(session_id=session, user_query=issue, issue_summary=issue)
        )

    first, created = report("one", "first report")
    assert created
    merged, created = report("two", "similar report")
    assert not created and merged.cluster_id == first.cluster_id
    assert merged.ticket_count == 2
    assert set(merged.session_ids) == {"one", "two"}
    other, created = report("three", "unrelated report")
    assert created and other.cluster_id != first.cluster_id
    assert len(manager.list_clusters()) == 2
