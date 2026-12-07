"""
Role Router Service — classify natural-language work and select an execution role.
"""
import logging
import re
from typing import Any, Dict, List, Optional

from app.services.agent.agent_role_profiles import ROLE_PROFILES

logger = logging.getLogger("runtimeforce.service.agent.role_router")


class RoleRouterService:
    """Classify user intent without limiting the agent to coding-only tasks."""

    _RULES = (
        (
            "workspace_management",
            "Operator",
            ["workspace", "filesystem", "file_operations", "tool_use", "code"],
            r"\b(move|rename|delete|remove|copy|organize|sort|folder|directory|file management)\b|"
            r"(перемест|перенес|переимен|удал|удалени|скопир|копир|организ|разлож|рассортир|"
            r"создай папк|создать папк|файл(?:ы|ов)? в папк|перенеси файлы)",
        ),
        (
            "ui_design",
            "Designer",
            ["code", "design", "ui"],
            r"\b(design|ui|css|tailwind|layout|ux|visual|responsive|styling)\b|"
            r"(дизайн|интерфейс|стил|вёрст|верст|макет|кнопк|адаптив)",
        ),
        (
            "architecture",
            "Architect",
            ["architecture", "reasoning", "code"],
            r"\b(architect|architecture|plan|design system|structure|decompose)\b|"
            r"(архитектур|спроектир|планирован|структур|декомпозиц|техническ.*план)",
        ),
        (
            "coding",
            "Implementer",
            ["code", "patch", "testing", "reasoning"],
            r"\b(implement|write code|create|fix|refactor|debug|build|test|deploy)\b|"
            r"(реализ|напис.*код|создай|исправ|почин|рефактор|отлад|собери|протестир|разработ)",
        ),
        (
            "research",
            "Researcher",
            ["reasoning", "research", "tool_use"],
            r"\b(research|investigate|analyze|compare|find out|look up)\b|"
            r"(исследуй|проанализируй|сравни|изучи|найди информацию|разберись|проведи анализ)",
        ),
        (
            "writing",
            "Writer",
            ["writing", "text"],
            r"\b(draft|write a post|write an email|article|description|rewrite|summarize)\b|"
            r"(напиши.{0,30}(?:пост|письмо|статью|описание|текст)|составь.{0,30}(?:письмо|пост|текст|описание)|"
            r"перепиши|отредактируй|суммируй|сделай резюме)",
        ),
    )

    async def classify_and_route(
        self,
        user_prompt: str,
        project_id: str = "default_project",
        user_id: str = "default_user",
        user_plan: str = "free",
        mode: str = "AUTO",
        enabled_models: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        prompt = str(user_prompt or "").strip()
        role = "Engineer"
        task_type = "general"
        capabilities = ["reasoning", "text"]
        matched = False

        for candidate_type, candidate_role, candidate_capabilities, pattern in self._RULES:
            if re.search(pattern, prompt, re.IGNORECASE):
                task_type = candidate_type
                role = candidate_role
                capabilities = list(candidate_capabilities)
                matched = True
                break

        if not matched and re.search(
            r"\b(review|inspect|audit|analyze code|explain code|understand code|"
            r"code review|security audit)\b|"
            r"(проверь код|проведи ревью|аудит кода|изучи код|объясни.{0,40}(?:код|функци|класс|метод|ошибк)|"
            r"разбери.{0,40}(?:код|функци|класс|метод|ошибк))",
            prompt,
            re.IGNORECASE,
        ):
            task_type = "software_analysis"
            role = "Engineer"
            capabilities = ["reasoning", "code"]

        profile = ROLE_PROFILES.get(role, ROLE_PROFILES["Engineer"])
        logger.info("[RoleRouter] role=%s task_type=%s mode=%s", role, task_type, mode)
        return {
            "role": role,
            "task_type": task_type,
            "suggested_capabilities": capabilities,
            "system_prompt": profile.get("system_prompt", ""),
            "requires_tool_calling": task_type in {
                "workspace_management", "ui_design", "architecture", "coding", "research"
            },
            "project_id": project_id,
            "user_plan": user_plan,
            "mode": mode,
        }
