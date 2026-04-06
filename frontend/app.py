"""Streamlit UI: explore, CRUD, RAG chat — polished layout."""

from __future__ import annotations

import html
import os
from typing import Any

import requests
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")

STATUS_OPTS = ("todo", "in_progress", "done", "blocked")
PRIORITY_OPTS = ("low", "medium", "high")
TOOL_OPTS = ("local", "asana", "trello", "clickup")

_UI_CSS = """
<style>
    /* Layout — room below fixed header / toolbar (was clipping status + actions). */
    section[data-testid="stMain"] .block-container,
    .main .block-container {
        padding-top: max(4.5rem, calc(0.5rem + env(safe-area-inset-top, 0px))) !important;
        padding-bottom: 2rem !important;
        padding-left: 1.5rem !important;
        padding-right: 1.5rem !important;
        max-width: 1280px;
    }
    /* Header strip */
    .ud-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        flex-wrap: wrap;
        gap: 0.75rem;
        padding: 0.75rem 0 1rem 0;
        margin-bottom: 0.25rem;
        border-bottom: 1px solid rgba(128, 128, 128, 0.25);
    }
    .ud-title {
        font-size: 1.65rem;
        font-weight: 650;
        letter-spacing: -0.02em;
        line-height: 1.2;
        margin: 0;
        background: linear-gradient(120deg, #6366f1 0%, #a855f7 50%, #ec4899 100%);
        -webkit-background-clip: text;
        -webkit-text-fill-color: transparent;
        background-clip: text;
    }
    .ud-sub {
        font-size: 0.82rem;
        color: rgba(120, 120, 120, 0.95);
        margin-top: 0.2rem;
    }
    /* Chat panel depth */
    [data-testid="stVerticalBlock"] > div [data-testid="stChatMessage"] {
        animation: fadeIn 0.25s ease-out;
    }
    @keyframes fadeIn {
        from { opacity: 0; transform: translateY(4px); }
        to { opacity: 1; transform: translateY(0); }
    }
    /* Assistant explanation block */
    .ud-explainer {
        margin-top: 0.5rem;
        padding: 0.65rem 0.85rem;
        border-radius: 8px;
        font-size: 0.88rem;
        line-height: 1.45;
        border-left: 3px solid #6366f1;
        background: rgba(99, 102, 241, 0.08);
    }
</style>
"""


def _inject_css() -> None:
    st.markdown(_UI_CSS, unsafe_allow_html=True)


def _get(path: str, params: dict | None = None) -> Any:
    r = requests.get(f"{BACKEND_URL}{path}", params=params or {}, timeout=120)
    r.raise_for_status()
    return r.json()


@st.cache_data(ttl=120, show_spinner="Loading live project data…")
def _get_live(path: str, live_clickup: bool = False) -> Any:
    """Cached GET for dashboard data.  Avoids hammering the ClickUp API on
    every Streamlit rerun.  TTL = 120 s; use the Refresh button to force."""
    params = {"live_clickup": "true"} if live_clickup else {}
    r = requests.get(f"{BACKEND_URL}{path}", params=params, timeout=120)
    r.raise_for_status()
    return r.json()


def _post(path: str, json: dict | None = None) -> Any:
    r = requests.post(f"{BACKEND_URL}{path}", json=json or {}, timeout=300)
    r.raise_for_status()
    if not r.content:
        return {}
    return r.json()


def _patch(path: str, json: dict) -> Any:
    r = requests.patch(f"{BACKEND_URL}{path}", json=json, timeout=60)
    r.raise_for_status()
    return r.json()


def _delete(path: str) -> None:
    r = requests.delete(f"{BACKEND_URL}{path}", timeout=60)
    r.raise_for_status()


def _find_comment_node(nodes: list, target_id: str) -> dict | None:
    for n in nodes:
        if n["id"] == target_id:
            return n
        r = _find_comment_node(n.get("replies") or [], target_id)
        if r:
            return r
    return None


def _flatten_comments(nodes: list, depth: int = 0) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for c in nodes:
        prefix = ("  " * depth) + "· "
        body_prev = (c.get("body") or "")[:48].replace("\n", " ")
        label = f"{prefix}{c.get('author', '?')}: {body_prev}"
        rows.append((c["id"], label))
        rows.extend(_flatten_comments(c.get("replies") or [], depth + 1))
    return rows


def _render_thread_comments(nodes: list[dict], depth: int = 0) -> None:
    for c in nodes:
        pad = "&nbsp;&nbsp;&nbsp;&nbsp;" * depth
        author = html.escape(c.get("author") or "?")
        body = "<br/>".join(html.escape(c.get("body") or "").split("\n"))
        st.markdown(
            f'{pad}<span style="opacity:0.9">**{author}**</span>  \n'
            f'{pad}<span style="font-size:0.92em;line-height:1.5">{body}</span>',
            unsafe_allow_html=True,
        )
        if c.get("replies"):
            _render_thread_comments(c["replies"], depth + 1)


st.set_page_config(
    page_title="Unified Intelligence",
    layout="wide",
    initial_sidebar_state="collapsed",
)

_inject_css()

if "selected_project_id" not in st.session_state:
    st.session_state.selected_project_id = None
if "selected_task_id" not in st.session_state:
    st.session_state.selected_task_id = None
if "chat_messages" not in st.session_state:
    st.session_state.chat_messages = []
if "pending_chat" not in st.session_state:
    st.session_state.pending_chat = None
if "chat_session_id" not in st.session_state:
    st.session_state.chat_session_id = None

# --- Compact header ---
hdr_l, hdr_m, hdr_r = st.columns([2.2, 1.2, 1])
with hdr_l:
    st.markdown(
        '<p class="ud-title">Unified Project Intelligence</p>'
        '<p class="ud-sub">Cross-tool portfolio view · RAG assistant · Local-first</p>',
        unsafe_allow_html=True,
    )
with hdr_m:
    api_ok = False
    try:
        h = _get("/health")
        api_ok = h.get("status") == "ok"
    except requests.RequestException:
        pass
    if api_ok:
        cu = h.get("clickup_configured")
        if cu:
            st.success("API online — ClickUp API key detected (live sync enabled) ✅")
        else:
            st.success("API online ✅")
    else:
        st.error("API offline — start the FastAPI server")
with hdr_r:
    if st.button(
        "Load demo data",
        help="Loads Asana + Trello mocks. ClickUp uses your live workspace if CLICKUP_API_KEY is set, otherwise mock ClickUp.",
        type="primary",
    ):
        try:
            res = _post("/api/sync", {})
            cu_src = res.get("clickup_source", "mock")
            st.toast(
                f"Loaded {res.get('projects', 0)} projects · {res.get('tasks', 0)} tasks · ClickUp: {cu_src}",
                icon="✅",
            )
            st.session_state.selected_project_id = None
            st.session_state.selected_task_id = None
            st.session_state.chat_messages = []
            st.rerun()
        except requests.RequestException as e:
            st.error(f"Sync failed: {e}")

st.divider()

tab_explore, tab_manage, tab_chat = st.tabs(["Dashboard", "Manage", "Assistant"])

# ========== Dashboard ==========
with tab_explore:
    _ref_col, _ = st.columns([0.25, 1])
    with _ref_col:
        if st.button("🔄 Refresh", key="dash_refresh", help="Clear cached data and reload from live APIs"):
            _get_live.clear()
            st.rerun()

    left, right = st.columns([1.35, 1])
    with left:
        try:
            projects = _get_live("/api/projects", live_clickup=True)
        except requests.RequestException as e:
            st.warning(f"Could not load projects: {e}")
            projects = []

        if not projects:
            st.info("No projects yet. Use **Load demo data** above or create one under **Manage**.")
        else:
            options = {f"{p['name']} · {p['tool']}": p["id"] for p in projects}
            labels = list(options.keys())
            default_ix = 0
            if st.session_state.selected_project_id in options.values():
                default_ix = list(options.values()).index(
                    st.session_state.selected_project_id
                )
            pick = st.selectbox("Active project", labels, index=default_ix, key="ex_proj")
            st.session_state.selected_project_id = options[pick]

            sel_proj = next(
                p for p in projects if p["id"] == st.session_state.selected_project_id
            )
            summ = sel_proj.get("task_summary", {})

            with st.container(border=True):
                st.markdown(f"### {sel_proj['name']}")
                st.caption(f"Source: `{sel_proj['tool']}` · id `{sel_proj['id'][:16]}…`")
                desc = sel_proj.get("description") or "*No description*"
                st.markdown(desc)

                m1, m2, m3 = st.columns(3)
                with m1:
                    st.metric("In progress", summ.get("ongoing", 0), help="status = in_progress")
                with m2:
                    st.metric("Pending", summ.get("pending", 0), help="todo + blocked")
                with m3:
                    st.metric("Done", summ.get("completed", 0))

            st.markdown("#### Tasks")
            try:
                tasks = _get_live(
                    f"/api/projects/{st.session_state.selected_project_id}/tasks",
                    live_clickup=True,
                )
            except requests.RequestException as e:
                st.error(str(e))
                tasks = []

            if sel_proj.get("tool") == "clickup":
                st.caption(
                    "This list is loaded from **ClickUp** via the live API when `CLICKUP_API_KEY` is set on the backend (Manage tab still uses the database only)."
                )

            if not tasks:
                st.caption("No tasks in this project.")
            else:
                task_labels = [
                    f"{t['name']} · {t['assignee']} · {t['status']}" for t in tasks
                ]
                task_ids = [t["id"] for t in tasks]
                t_ix = 0
                if st.session_state.selected_task_id in task_ids:
                    t_ix = task_ids.index(st.session_state.selected_task_id)
                t_pick = st.selectbox(
                    "Select a task",
                    task_labels,
                    index=t_ix,
                    key="ex_task",
                    label_visibility="collapsed",
                )
                st.session_state.selected_task_id = task_ids[task_labels.index(t_pick)]

                try:
                    task_detail = _get_live(
                        f"/api/tasks/{st.session_state.selected_task_id}",
                        live_clickup=True,
                    )
                except requests.RequestException:
                    task_detail = None

                if task_detail:
                    with st.container(border=True):
                        st.markdown(f"**{task_detail['name']}**")
                        chips = (
                            f"`{task_detail['status']}` · **{task_detail['assignee']}** · "
                            f"prio **{task_detail['priority']}** · due **{task_detail['due_date'] or '—'}** · "
                            f"`{task_detail['source_tool']}`"
                        )
                        st.markdown(chips)
                        st.markdown("##### Discussion")
                        comments = task_detail.get("comments") or []
                        if not comments:
                            st.caption("No comments yet.")
                        else:
                            _render_thread_comments(comments)

    with right:
        st.markdown("##### Quick tips")
        st.markdown(
            """
            - Use **Manage** to add or edit work items.
            - **Assistant** answers from your indexed tasks (sync or save after edits).
            - Demo load **overwrites** the database.
            """
        )

# ========== Manage (sub-tabs) ==========
with tab_manage:
    try:
        projects = _get("/api/projects")
    except requests.RequestException:
        projects = []

    if not projects:
        st.info("Create a project below, or load demo data from the header.")

    m_projects, m_tasks, m_comments = st.tabs(["Projects", "Tasks", "Comments"])

    with m_projects:
        st.caption("Create, update, or remove projects.")
        c_new, c_ed = st.columns(2, gap="large")
        with c_new:
            st.markdown("**New project**")
            with st.form("create_project", clear_on_submit=True):
                np_name = st.text_input("Name", placeholder="Q2 Launch")
                np_desc = st.text_area("Description", placeholder="Goals, scope…", height=100)
                np_tool = st.selectbox("Tool label", TOOL_OPTS, index=0)
                if st.form_submit_button("Create", type="primary", use_container_width=True):
                    if not (np_name or "").strip():
                        st.error("Name is required.")
                    else:
                        try:
                            _post(
                                "/api/projects",
                                {
                                    "name": np_name.strip(),
                                    "description": (np_desc or "").strip(),
                                    "tool": np_tool,
                                },
                            )
                            st.toast("Project created", icon="✅")
                            st.rerun()
                        except requests.RequestException as e:
                            st.error(str(e))

        with c_ed:
            st.markdown("**Edit or delete**")
            if not projects:
                st.caption("No projects yet.")
            else:
                pid_by_label = {
                    f"{p['name']} ({p['tool']})": p["id"] for p in projects
                }
                m_plabel = st.selectbox("Choose project", list(pid_by_label.keys()))
                mp_id = pid_by_label[m_plabel]
                mp = next(p for p in projects if p["id"] == mp_id)
                with st.form("edit_project"):
                    ep_name = st.text_input("Name", value=mp["name"])
                    ep_desc = st.text_area(
                        "Description", value=mp.get("description") or "", height=100
                    )
                    ep_tool = st.selectbox(
                        "Tool",
                        TOOL_OPTS,
                        index=TOOL_OPTS.index(mp["tool"])
                        if mp["tool"] in TOOL_OPTS
                        else 0,
                    )
                    confirm_pr_del = st.checkbox("I understand delete removes all tasks & comments")
                    csave, cdel = st.columns(2)
                    with csave:
                        save_pr = st.form_submit_button("Save", type="primary", use_container_width=True)
                    with cdel:
                        del_pr = st.form_submit_button("Delete", use_container_width=True)

                if save_pr:
                    try:
                        _patch(
                            f"/api/projects/{mp_id}",
                            {
                                "name": ep_name.strip(),
                                "description": (ep_desc or "").strip(),
                                "tool": ep_tool,
                            },
                        )
                        st.toast("Saved", icon="✅")
                        st.rerun()
                    except requests.RequestException as e:
                        st.error(str(e))
                if del_pr:
                    if not confirm_pr_del:
                        st.warning("Confirm deletion with the checkbox.")
                    else:
                        try:
                            _delete(f"/api/projects/{mp_id}")
                            if st.session_state.selected_project_id == mp_id:
                                st.session_state.selected_project_id = None
                                st.session_state.selected_task_id = None
                            st.toast("Project deleted", icon="🗑️")
                            st.rerun()
                        except requests.RequestException as e:
                            st.error(str(e))

    with m_tasks:
        st.caption("Tasks belong to a project.")
        if not projects:
            st.warning("Add a project first.")
        else:
            pid_opts = {f"{p['name']} · {p['tool']}": p["id"] for p in projects}
            task_project_id_key = st.selectbox(
                "Target project",
                list(pid_opts.keys()),
                index=(
                    list(pid_opts.values()).index(st.session_state.selected_project_id)
                    if st.session_state.selected_project_id in pid_opts.values()
                    else 0
                ),
            )
            tp_id = pid_opts[task_project_id_key]

            t_new, t_ed = st.columns(2, gap="large")
            with t_new:
                st.markdown("**New task**")
                with st.form("create_task", clear_on_submit=True):
                    tk_name = st.text_input("Title", placeholder="Ship milestone")
                    tk_stat = st.selectbox("Status", STATUS_OPTS)
                    tk_asg = st.text_input("Assignee", value="Unassigned")
                    tk_pri = st.selectbox("Priority", PRIORITY_OPTS, index=1)
                    tk_due = st.text_input("Due date", placeholder="YYYY-MM-DD")
                    if st.form_submit_button("Create task", type="primary", use_container_width=True):
                        if not (tk_name or "").strip():
                            st.error("Title required.")
                        else:
                            try:
                                _post(
                                    f"/api/projects/{tp_id}/tasks",
                                    {
                                        "name": tk_name.strip(),
                                        "status": tk_stat,
                                        "assignee": tk_asg,
                                        "priority": tk_pri,
                                        "due_date": tk_due.strip(),
                                        "source_tool": "local",
                                    },
                                )
                                st.toast("Task created", icon="✅")
                                st.rerun()
                            except requests.RequestException as e:
                                st.error(str(e))

            with t_ed:
                st.markdown("**Edit or delete**")
                try:
                    project_tasks = _get(f"/api/projects/{tp_id}/tasks")
                except requests.RequestException:
                    project_tasks = []
                if not project_tasks:
                    st.caption("No tasks in this project.")
                else:
                    tmap = {
                        f"{t['name']} [{t['status']}]": t["id"] for t in project_tasks
                    }
                    et_label = st.selectbox("Task", list(tmap.keys()))
                    et_id = tmap[et_label]
                    et = next(t for t in project_tasks if t["id"] == et_id)
                    with st.form("edit_task"):
                        u_name = st.text_input("Title", value=et["name"])
                        u_stat = st.selectbox(
                            "Status",
                            STATUS_OPTS,
                            index=STATUS_OPTS.index(et["status"])
                            if et["status"] in STATUS_OPTS
                            else 0,
                        )
                        u_asg = st.text_input("Assignee", value=et["assignee"])
                        u_pri = st.selectbox(
                            "Priority",
                            PRIORITY_OPTS,
                            index=PRIORITY_OPTS.index(et["priority"])
                            if et["priority"] in PRIORITY_OPTS
                            else 1,
                        )
                        u_due = st.text_input("Due date", value=et["due_date"] or "")
                        u_src = st.text_input(
                            "Source label", value=et["source_tool"] or "local"
                        )
                        es, ed_ = st.columns(2)
                        with es:
                            et_save = st.form_submit_button(
                                "Save", type="primary", use_container_width=True
                            )
                        with ed_:
                            et_del = st.form_submit_button(
                                "Delete", use_container_width=True
                            )
                    if et_save:
                        try:
                            _patch(
                                f"/api/tasks/{et_id}",
                                {
                                    "name": u_name.strip(),
                                    "status": u_stat,
                                    "assignee": u_asg,
                                    "priority": u_pri,
                                    "due_date": u_due.strip(),
                                    "source_tool": u_src.strip(),
                                },
                            )
                            st.toast("Task updated", icon="✅")
                            st.rerun()
                        except requests.RequestException as e:
                            st.error(str(e))
                    if et_del:
                        try:
                            _delete(f"/api/tasks/{et_id}")
                            if st.session_state.selected_task_id == et_id:
                                st.session_state.selected_task_id = None
                            st.toast("Task deleted", icon="🗑️")
                            st.rerun()
                        except requests.RequestException as e:
                            st.error(str(e))

    with m_comments:
        st.caption("Threaded comments on tasks.")
        if not projects:
            st.warning("Add a project and task first.")
        else:
            pid_opts = {f"{p['name']} · {p['tool']}": p["id"] for p in projects}
            cproj = st.selectbox("Project", list(pid_opts.keys()), key="cmt_proj")
            c_proj_id = pid_opts[cproj]
            try:
                c_tasks = _get(f"/api/projects/{c_proj_id}/tasks")
            except requests.RequestException:
                c_tasks = []
            if not c_tasks:
                st.caption("No tasks — create one under **Tasks**.")
            else:
                ct_map = {
                    f"{x['name']} · {x['status']} ({x['id'][:8]})": x["id"]
                    for x in c_tasks
                }
                c_task_label = st.selectbox("Task", list(ct_map.keys()), key="cmt_task_sel")
                c_task_id = ct_map[c_task_label]
                try:
                    td = _get(f"/api/tasks/{c_task_id}")
                except requests.RequestException:
                    td = None
                flat: list[tuple[str, str]] = []
                if td and td.get("comments"):
                    flat = _flatten_comments(td["comments"])

                a_new, a_ed = st.columns(2, gap="large")
                with a_new:
                    st.markdown("**Add**")
                    with st.form("add_comment", clear_on_submit=True):
                        ca_author = st.text_input("Your name")
                        ca_body = st.text_area("Comment", height=100)
                        parent_choices = ["(top-level)"] + [x[0] for x in flat]
                        ca_par = st.selectbox("Reply to", parent_choices)
                        if st.form_submit_button("Post", type="primary", use_container_width=True):
                            if not (ca_author or "").strip() or not (ca_body or "").strip():
                                st.error("Author and comment required.")
                            else:
                                payload = {
                                    "author": ca_author.strip(),
                                    "body": ca_body.strip(),
                                }
                                if ca_par != "(top-level)":
                                    payload["parent_id"] = ca_par
                                try:
                                    _post(f"/api/tasks/{c_task_id}/comments", payload)
                                    st.toast("Posted", icon="✅")
                                    st.rerun()
                                except requests.RequestException as e:
                                    st.error(str(e))

                with a_ed:
                    st.markdown("**Edit or remove thread**")
                    if not flat:
                        st.caption("No comments on this task.")
                    else:
                        id_labels = {lbl: cid for cid, lbl in flat}
                        pick_lbl = st.selectbox("Comment", list(id_labels.keys()), key="ed_cmt_pick")
                        ecid = id_labels[pick_lbl]
                        cur = (
                            _find_comment_node(td["comments"], ecid)
                            if td and td.get("comments")
                            else None
                        )
                        if cur:
                            with st.form("edit_comment"):
                                u_auth = st.text_input("Author", value=cur["author"])
                                u_body = st.text_area("Body", value=cur["body"], height=120)
                                s1, s2 = st.columns(2)
                                with s1:
                                    sb_c = st.form_submit_button(
                                        "Save", type="primary", use_container_width=True
                                    )
                                with s2:
                                    del_c = st.form_submit_button(
                                        "Delete thread", use_container_width=True
                                    )
                            if sb_c:
                                try:
                                    _patch(
                                        f"/api/comments/{ecid}",
                                        {
                                            "author": u_auth.strip(),
                                            "body": u_body.strip(),
                                        },
                                    )
                                    st.toast("Saved", icon="✅")
                                    st.rerun()
                                except requests.RequestException as e:
                                    st.error(str(e))
                            if del_c:
                                try:
                                    _delete(f"/api/comments/{ecid}")
                                    st.toast("Removed", icon="🗑️")
                                    st.rerun()
                                except requests.RequestException as e:
                                    st.error(str(e))

# ========== Assistant (chat UI) ==========
with tab_chat:
    st.caption(
        "Sessions persist in SQLite; each thread has its own agent + Ollama history. "
        "Tune Jarvis instructions in `backend/rag/agent_runner.py` (tools in `agent_tools.py` / `clickup_tool.py`)."
    )

    sess_col, main_col = st.columns([1, 2.6], gap="medium")
    with sess_col:
        st.markdown("**Chat sessions**")
        try:
            sessions = _get("/api/chat/sessions")
        except requests.RequestException:
            sessions = []
        if st.button("＋ New chat", use_container_width=True, key="ud_new_chat"):
            try:
                created = _post("/api/chat/sessions", {})
                st.session_state.chat_session_id = created.get("id")
                st.session_state.chat_messages = []
                st.session_state.pending_chat = None
                st.rerun()
            except requests.RequestException as e:
                st.error(str(e))
        for s in sessions or []:
            sid = s.get("id") or ""
            label = (s.get("title") or "Untitled")[:42]
            if sid == st.session_state.chat_session_id:
                label = "● " + label
            if sid and st.button(label, use_container_width=True, key=f"ud_sess_{sid}"):
                try:
                    raw_msgs = _get(f"/api/chat/sessions/{sid}/messages")
                    st.session_state.chat_session_id = sid
                    st.session_state.chat_messages = []
                    for m in raw_msgs:
                        role = m.get("role")
                        if role == "user":
                            st.session_state.chat_messages.append(
                                {"role": "user", "content": m.get("content") or ""}
                            )
                        elif role == "assistant":
                            st.session_state.chat_messages.append(
                                {
                                    "role": "assistant",
                                    "content": m.get("content") or "",
                                    "explanation": (m.get("explanation") or "").strip(),
                                    "source_tasks": m.get("source_tasks") or [],
                                }
                            )
                    st.session_state.pending_chat = None
                    st.rerun()
                except requests.RequestException as e:
                    st.error(str(e))

    with main_col:
        if "ud_delete_session_confirm" not in st.session_state:
            st.session_state.ud_delete_session_confirm = False

        act_col, del_col = st.columns([1.2, 1.2])
        with act_col:
            if st.button(
                "Clear conversation",
                use_container_width=True,
                key="ud_clear_chat",
                help="Empty this thread on screen and reset LLM memory for this session (keeps the session in the list)",
            ):
                sid = st.session_state.chat_session_id
                if sid:
                    try:
                        _delete(f"/api/chat/sessions/{sid}/messages")
                    except requests.RequestException as e:
                        st.error(f"Could not clear history: {e}")
                        st.stop()
                st.session_state.chat_messages = []
                st.session_state.pending_chat = None
                st.session_state.ud_delete_session_confirm = False
                st.rerun()
        with del_col:
            if st.button(
                "Delete session…",
                use_container_width=True,
                key="ud_delete_session_btn",
                type="secondary",
                help="Remove this chat from the sidebar and delete its stored messages",
            ):
                if not st.session_state.chat_session_id:
                    st.toast("Select or start a chat session first.", icon="⚠️")
                else:
                    st.session_state.ud_delete_session_confirm = True
                    st.rerun()

        if st.session_state.ud_delete_session_confirm:
            sid = st.session_state.chat_session_id
            st.warning(
                "Delete this chat session permanently? It will disappear from the list and all messages will be removed."
            )
            d1, d2 = st.columns(2)
            with d1:
                if st.button("Yes, delete session", key="ud_delete_yes", type="primary"):
                    st.session_state.ud_delete_session_confirm = False
                    if sid:
                        try:
                            _delete(f"/api/chat/sessions/{sid}")
                        except requests.RequestException as e:
                            st.error(str(e))
                            st.stop()
                    st.session_state.chat_session_id = None
                    st.session_state.chat_messages = []
                    st.session_state.pending_chat = None
                    st.toast("Session deleted", icon="🗑️")
                    st.rerun()
            with d2:
                if st.button("Cancel", key="ud_delete_no"):
                    st.session_state.ud_delete_session_confirm = False
                    st.rerun()

        for msg in st.session_state.chat_messages:
            with st.chat_message(
                msg["role"], avatar="🧑‍💻" if msg["role"] == "user" else "✨"
            ):
                if msg.get("error"):
                    st.error(msg["error"])
                else:
                    st.markdown(msg.get("content") or "_Empty reply_")
                    expl = msg.get("explanation") or ""
                    if expl and msg["role"] == "assistant":
                        safe = "<br/>".join(html.escape(expl).split("\n"))
                        st.markdown(
                            f'<div class="ud-explainer"><strong>Why</strong><br/>{safe}</div>',
                            unsafe_allow_html=True,
                        )
                    stasks = msg.get("source_tasks") or []
                    if stasks and msg["role"] == "assistant":
                        st.caption("Sources: " + ", ".join(str(t) for t in stasks[:12]))

        if st.session_state.pending_chat:
            q = st.session_state.pending_chat
            st.session_state.pending_chat = None
            with st.chat_message("assistant", avatar="✨"):
                try:
                    with st.spinner("Retrieving context & generating response…"):
                        hist = [
                            {"role": m["role"], "content": m.get("content") or ""}
                            for m in st.session_state.chat_messages[:-1]
                            if m.get("role") in ("user", "assistant") and not m.get("error")
                        ]
                        body = {"query": q, "history": hist}
                        if st.session_state.chat_session_id:
                            body["session_id"] = st.session_state.chat_session_id
                        out = _post("/api/chat", body)
                    sid = out.get("session_id")
                    if sid:
                        st.session_state.chat_session_id = sid
                    st.session_state.chat_messages.append(
                        {
                            "role": "assistant",
                            "content": (out.get("answer") or "").strip()
                            or "_No answer returned._",
                            "explanation": (out.get("explanation") or "").strip(),
                            "source_tasks": out.get("source_tasks") or [],
                        }
                    )
                except requests.HTTPError as e:
                    st.session_state.chat_messages.append(
                        {
                            "role": "assistant",
                            "content": "",
                            "explanation": "",
                            "error": getattr(e.response, "text", None) or str(e),
                        }
                    )
                except requests.RequestException as e:
                    st.session_state.chat_messages.append(
                        {
                            "role": "assistant",
                            "content": "",
                            "explanation": "",
                            "error": str(e),
                        }
                    )
            st.rerun()

        if prompt := st.chat_input("Ask anything about your projects and tasks…"):
            st.session_state.chat_messages.append(
                {"role": "user", "content": prompt.strip()}
            )
            st.session_state.pending_chat = prompt.strip()
            st.rerun()
