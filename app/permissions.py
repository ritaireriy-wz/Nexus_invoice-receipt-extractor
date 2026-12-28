"""What each role may do. The API checks this table on every request; the pages only read it."""

ROLES = {
    "staff": "Staff",
    "bookkeeper": "Bookkeeper",
    "owner": "Owner",
    "accountant": "External accountant",
}

_ALLOWED = {
    "upload": {"staff", "bookkeeper", "owner"},
    "view_all": {"bookkeeper", "owner", "accountant"},
    "correct": {"bookkeeper", "owner"},
    "approve": {"bookkeeper", "owner"},
    "dashboard": {"bookkeeper", "owner", "accountant"},
    "export": {"bookkeeper", "owner", "accountant"},
    "delete": {"owner"},
    "manage": {"owner"},
}


def can(role: str, action: str) -> bool:
    return role in _ALLOWED[action]
