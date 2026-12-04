from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator


def test_repeat_request_is_detected_in_russian_and_english():
    assert AgentLoopCoordinator._is_short_followup_request("повтори еще раз")
    assert AgentLoopCoordinator._is_short_followup_request("повтори ещё раз")
    assert AgentLoopCoordinator._is_short_followup_request("еще раз")
    assert AgentLoopCoordinator._is_short_followup_request("try again")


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
