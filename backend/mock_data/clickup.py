"""Mock ClickUp-shaped payload (hierarchical statuses and assignees)."""


def get_clickup_payload():
    return {
        "projects": [
            {
                "id": "cu-prod-launch",
                "name": "Project Alpha",
                "content": "Product launch checklist and GTM.",
                "tasks": [
                    {
                        "id": "cu-task-qa",
                        "name": "QA sign-off",
                        "status": {"status": "in progress"},
                        "assignees": [{"username": "alex"}],
                        "due_date": "1681776000000",
                        "comments": [
                            {
                                "id": "cu-c1",
                                "user": {"username": "alex"},
                                "comment_text": "Two cases still red",
                                "parent": None,
                            },
                            {
                                "id": "cu-c2",
                                "user": {"username": "dana"},
                                "comment_text": "On it today",
                                "parent": "cu-c1",
                            },
                        ],
                    },
                    {
                        "id": "cu-task-docs",
                        "name": "Write release notes",
                        "status": {"status": "to do"},
                        "assignees": [],
                        "due_date": "1690848000000",
                        "comments": [],
                    },
                    {
                        "id": "cu-task-overdue",
                        "name": "Stakeholder demo prep",
                        "status": {"status": "done"},
                        "assignees": [{"username": "alex"}, {"username": "dana"}],
                        "due_date": "1577836800000",
                        "comments": [],
                    },
                ],
            }
        ]
    }


def normalize_clickup_status(status_obj: dict) -> str:
    raw = (status_obj or {}).get("status", "").lower().replace(" ", "_")
    mapping = {
        "to_do": "todo",
        "todo": "todo",
        "in_progress": "in_progress",
        "complete": "done",
        "completed": "done",
        "done": "done",
        "blocked": "blocked",
        "closed": "done",
    }
    return mapping.get(raw, "todo")
