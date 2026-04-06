"""Mock Asana-shaped API payload (distinct field names vs Trello/ClickUp)."""


def get_asana_payload():
    return {
        "data": {
            "projects": [
                {
                    "gid": "asana-proj-website-revamp",
                    "name": "Website Revamp",
                    "notes": "Rebuild corporate site and auth flows.",
                    "tasks": [
                        {
                            "gid": "asana-task-login",
                            "name": "Fix login bug",
                            "completed": False,
                            "assignee": {"name": "John"},
                            "due_on": "2026-04-10",
                            "comments": [
                                {
                                    "gid": "asana-c1",
                                    "author": "John",
                                    "text": "API failing",
                                    "parent_gid": None,
                                },
                                {
                                    "gid": "asana-c2",
                                    "author": "Alice",
                                    "text": "Investigating",
                                    "parent_gid": "asana-c1",
                                },
                                {
                                    "gid": "asana-c3",
                                    "author": "John",
                                    "text": "Fix before release",
                                    "parent_gid": "asana-c1",
                                },
                            ],
                        },
                        {
                            "gid": "asana-task-seo",
                            "name": "SEO audit",
                            "completed": True,
                            "assignee": {"name": "Maria"},
                            "due_on": "2026-03-01",
                            "comments": [],
                        },
                        {
                            "gid": "asana-task-blocked",
                            "name": "Waiting on legal copy",
                            "completed": False,
                            "assignee": {"name": "Maria"},
                            "due_on": "2026-04-20",
                            "comments": [],
                        },
                    ],
                }
            ]
        }
    }


def normalize_asana_status(task: dict) -> str:
    if task.get("completed"):
        return "done"
    name = (task.get("name") or "").lower()
    if "waiting" in name or "blocked" in name:
        return "blocked"
    return "in_progress"
