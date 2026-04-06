"""Mock Trello-shaped payload (lists and cards)."""


def get_trello_payload():
    return {
        "board": {
            "id": "trello-board-marketing",
            "name": "Marketing Board",
            "desc": "Campaigns and content calendar.",
            "lists": [
                {"id": "lst-todo", "name": "To Do"},
                {"id": "lst-doing", "name": "Doing"},
                {"id": "lst-done", "name": "Done"},
                {"id": "lst-blocked", "name": "Blocked"},
            ],
            "cards": [
                {
                    "id": "trello-card-ui",
                    "name": "Update UI",
                    "idList": "lst-doing",
                    "due": "2026-04-08T00:00:00.000Z",
                    "members": [{"fullName": "Sam"}],
                    "comments": [
                        {
                            "id": "tr-c1",
                            "memberCreator": {"fullName": "Sam"},
                            "data": {"text": "Draft screens ready"},
                            "parent": None,
                        }
                    ],
                },
                {
                    "id": "trello-card-newsletter",
                    "name": "April newsletter",
                    "idList": "lst-todo",
                    "due": "2026-04-25T00:00:00.000Z",
                    "members": [{"fullName": "Priya"}, {"fullName": "Sam"}],
                    "comments": [],
                },
                {
                    "id": "trello-card-blog",
                    "name": "Publish blog post",
                    "idList": "lst-done",
                    "due": "2026-03-15T00:00:00.000Z",
                    "members": [{"fullName": "Priya"}],
                    "comments": [],
                },
            ],
        }
    }


def trello_list_to_status(list_id: str, lists: list) -> str:
    by_id = {l["id"]: l["name"].lower() for l in lists}
    name = by_id.get(list_id, "")
    if "doing" in name:
        return "in_progress"
    if "done" in name:
        return "done"
    if "block" in name:
        return "blocked"
    return "todo"
