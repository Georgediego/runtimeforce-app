from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator


def test_repeat_request_is_detected_in_russian_and_english():
    assert AgentLoopCoordinator._is_short_followup_request("повтори еще раз")
    assert AgentLoopCoordinator._is_short_followup_request("повтори ещё раз")
    assert AgentLoopCoordinator._is_short_followup_request("еще раз")
    assert AgentLoopCoordinator._is_short_followup_request("try again")



def test_status_and_report_prompts_are_followups_to_previous_task():
    for prompt in (
        "выдай отчет",
        "что сделано",
        "что?",
        "почему?",
        "статус",
        "отвечай по русский",
        "отвечай по-русски",
        "report",
        "what?",
    ):
        assert AgentLoopCoordinator._is_short_followup_request(prompt), prompt

def test_new_task_is_not_treated_as_followup():
    assert not AgentLoopCoordinator._is_short_followup_request("Открой локальный сайт и проверь форму")
    assert not AgentLoopCoordinator._is_short_followup_request("")


def test_followup_requires_both_prior_user_and_assistant_messages_in_same_session():
    assert not AgentLoopCoordinator._has_current_session_context([])
    assert not AgentLoopCoordinator._has_current_session_context([
        {"role": "user", "content": "Открой сайт"}
    ])
    assert not AgentLoopCoordinator._has_current_session_context([
        {"role": "assistant", "content": "Готово"}
    ])
    assert AgentLoopCoordinator._has_current_session_context([
        {"role": "user", "content": "Открой сайт"},
        {"role": "assistant", "content": "Сайт открыт"},
    ])


def test_context_from_another_session_cannot_be_substituted():
    current_session_history = []
    previous_chat_history = [
        {"role": "user", "content": "Открой браузер"},
        {"role": "assistant", "content": "Браузер открыт"},
    ]

    assert AgentLoopCoordinator._is_short_followup_request("повтори еще раз")
    assert not AgentLoopCoordinator._has_current_session_context(current_session_history)
    assert AgentLoopCoordinator._has_current_session_context(previous_chat_history)



def test_previous_operation_phrase_is_detected_as_followup():
    assert AgentLoopCoordinator._is_short_followup_request("Предыдущую операцию")
    assert AgentLoopCoordinator._is_short_followup_request("Повтори предыдущую операцию")


def test_browser_test_request_uses_compact_tool_catalog():
    names = [
        "execute_command", "read_workspace_file", "write_workspace_file",
        "scan_workspace", "search_grep", "apply_code_patch",
        "browser_launch", "browser_navigate", "browser_screenshot",
        "browser_inspect", "browser_click", "browser_fill", "browser_type",
        "browser_press", "browser_scroll", "browser_close",
        "git_status", "desktop_screenshot",
    ]
    manifest = [
        {"type": "function", "function": {"name": name}}
        for name in names
    ]
    selected = AgentLoopCoordinator._select_tools_for_request(
        manifest,
        "Создай тестовое веб-приложение, открой в Chromium, сделай скриншот и проверь ошибки JavaScript",
        "AUTO",
        workspace_task=True,
        desktop_task=False,
    )
    selected_names = {item["function"]["name"] for item in selected}
    assert selected_names == {
        "execute_command", "write_workspace_file",
        "browser_launch", "browser_navigate", "browser_screenshot",
        "browser_inspect", "browser_close",
    }


def test_failed_task_is_saved_as_assistant_turn_for_retry():
    class FakeConversationRepo:
        def __init__(self):
            self.saved = []

        def append_message(self, **kwargs):
            self.saved.append(kwargs)
            return len(self.saved)

    repo = FakeConversationRepo()
    coordinator = AgentLoopCoordinator(
        orchestrator_service=None,
        conversation_repo=repo,
    )
    coordinator._persist_failed_task_message(
        session_id="session-a",
        user_id="user-a",
        project_id="project-a",
        error_text="Prompt exceeds model request budget",
    )
    assert len(repo.saved) == 1
    assert repo.saved[0]["role"] == "assistant"
    assert "Prompt exceeds model request budget" in repo.saved[0]["content"]

def test_browser_task_requires_all_verified_steps_before_completion():
    required = AgentLoopCoordinator._browser_task_missing_steps(set())
    assert len(required) == 5
    completed = {
        "write_workspace_file", "execute_command", "browser_launch",
        "browser_screenshot", "browser_inspect",
    }
    assert AgentLoopCoordinator._browser_task_missing_steps(completed) == []


def test_only_explicit_retry_or_continue_resumes_execution():
    assert AgentLoopCoordinator._is_resume_followup_request("продолжай")
    assert AgentLoopCoordinator._is_resume_followup_request("повтори еще раз")
    assert AgentLoopCoordinator._is_resume_followup_request("try again")
    assert not AgentLoopCoordinator._is_resume_followup_request("выдай отчет")
    assert not AgentLoopCoordinator._is_resume_followup_request("что?")
    assert not AgentLoopCoordinator._is_resume_followup_request("отвечай по русский")

