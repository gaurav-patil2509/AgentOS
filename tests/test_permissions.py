from app.security.permissions import Decision, PermissionLevel, PermissionManager


def test_levels_1_2_automatic_by_default():
    pm = PermissionManager(2, 2)
    assert pm.evaluate("t", PermissionLevel.READ).allowed
    assert pm.evaluate("t", PermissionLevel.APPLICATION_CONTROL).allowed


def test_higher_levels_denied_when_not_enabled():
    pm = PermissionManager(2, 2)
    for lvl in (PermissionLevel.WRITE, PermissionLevel.COMMAND_EXECUTION, PermissionLevel.PRIVILEGED):
        assert pm.evaluate("t", lvl).decision is Decision.DENY


def test_enabled_but_not_automatic_requires_approval():
    pm = PermissionManager(4, 2)
    assert pm.evaluate("t", PermissionLevel.WRITE).decision is Decision.REQUIRE_APPROVAL
    assert pm.evaluate("t", PermissionLevel.PRIVILEGED).decision is Decision.DENY


def test_auto_cannot_exceed_enabled():
    assert PermissionManager(1, 5).auto_approve_max_level == PermissionLevel.READ


def test_describe_states():
    states = {d["name"]: d["state"] for d in PermissionManager(3, 2).describe()}
    assert states["READ"] == "automatic" and states["WRITE"] == "requires_approval" and states["PRIVILEGED"] == "disabled"
