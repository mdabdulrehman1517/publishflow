import itertools

from flipos_instagram.domain.permissions import ALL_ACTIONS, ROLE_ACTIONS, Role, role_allows
from flipos_instagram.domain.states import (
    POST_INTENT_STATUSES,
    RESUME_STEPS,
    TERMINAL_STATUSES,
    TRANSITIONS,
    PostStatus,
    find_transition,
    transitions_from,
)

S = PostStatus


def test_every_status_is_in_the_table_and_terminals_have_no_exits():
    for s in PostStatus:
        if s in TERMINAL_STATUSES:
            assert transitions_from(s) == ()
        else:
            assert transitions_from(s), f"{s} has no way out and is not terminal"
    assert {S.PUBLISHED, S.CANCELLED, S.FAILED} == set(TERMINAL_STATUSES)
    for t in TRANSITIONS:
        assert t.source not in TERMINAL_STATUSES, f"{t.action} leaves a terminal state"


def test_happy_path_and_direct_draft_to_pending():
    # Prompt 6: the publish path runs through the local preparation and the due handoff, then the intent.
    path = [S.DRAFT, S.AWAITING_APPROVAL, S.PENDING, S.QUEUED, S.PREPARING, S.PREPARED, S.AWAITING_PUBLISHER,
            S.PUBLISHING, S.PUBLISHED]
    for a, b in itertools.pairwise(path):
        assert any(t.target == b for t in transitions_from(a)), (a, b)
    assert find_transition(S.DRAFT, "schedule").target == S.PENDING


def test_unknown_publish_can_only_reconcile_never_dispatch():
    # Prompt 6 (T6-29): only SYSTEM evidence transitions leave UNKNOWN_PUBLISH, and only to an
    # evidence-backed published state. No user/client assertion route exists any more.
    exits = {t.target for t in transitions_from(S.UNKNOWN_PUBLISH)}
    assert exits == {S.PUBLISHED, S.PUBLISHED_ID_PENDING}
    assert all(t.action.startswith("reconcile_") and t.actor == "system" for t in transitions_from(S.UNKNOWN_PUBLISH))
    for bad in (S.PENDING, S.QUEUED, S.PREPARING, S.READY, S.PUBLISHING, S.RETRY_WAIT, S.DRAFT):
        assert bad not in exits
    # and no step name lets RETRY_WAIT resume into a blind re-publish after UNKNOWN
    assert "RECONCILE" not in RESUME_STEPS


def test_nothing_transitions_into_unknown_except_publishing():
    assert {t.source for t in TRANSITIONS if t.target == S.UNKNOWN_PUBLISH} == {S.PUBLISHING}


def test_post_intent_statuses_never_lead_back_and_users_cannot_move_them():
    for t in TRANSITIONS:
        if t.source in POST_INTENT_STATUSES:
            assert t.target in POST_INTENT_STATUSES, t
            assert t.actor == "system", t
    assert not any(t.actor == "user" and t.action.startswith("reconcile") for t in TRANSITIONS)
    assert {t.source for t in TRANSITIONS if t.target == S.PUBLISHING} == {S.AWAITING_PUBLISHER}


def test_system_transitions_have_no_permission_and_user_ones_do():
    for t in TRANSITIONS:
        if t.actor == "user":
            assert t.permission in ALL_ACTIONS
        else:
            assert t.permission is None


def test_no_duplicate_action_per_source():
    seen = set()
    for t in TRANSITIONS:
        assert (t.source, t.action) not in seen
        seen.add((t.source, t.action))


def test_role_matrix_least_privilege():
    assert not role_allows("viewer", "post.create")
    assert not role_allows("editor", "post.approve")
    assert not role_allows("editor", "membership.manage")
    assert not role_allows("editor", "audit.read")
    assert not role_allows("approver", "post.update")
    assert role_allows("approver", "post.approve")
    assert role_allows("admin", "membership.manage")
    assert not role_allows("nonsense", "post.read")
    for role in Role:
        assert ROLE_ACTIONS[role] <= ALL_ACTIONS
