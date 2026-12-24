"""Adapt global coordinator prompts without changing project task paths."""
from pathlib import Path
import re


SOURCE = Path(__file__).resolve().parents[1] / "agent"
ROLES = ("core/openagent", "core/opencoder", "subagents/core/batch-executor")
IDS = {
    "ContextScout": "core/contextscout",
    "ExternalScout": "core/externalscout",
    "TaskManager": "core/task-manager",
    "BatchExecutor": "core/batch-executor",
    "DocWriter": "core/documentation",
    "CoderAgent": "code/coder-agent",
    "CodeReviewer": "code/reviewer",
    "TestEngineer": "code/test-engineer",
}


BUDGET_RULE = (
    "5. **Бюджетный контроль:** перед запуском GLM и при сводке /tokens проверять квоту Z.AI "
    "через `python3 -IB ~/.config/opencode/scripts/zai_quota.py`. Показывать время проверки с часовым поясом, "
    "использовано и осталось за 5 ч, время сброса, отдельно неделю и MCP. Нет данных — «неизвестно», "
    "уточнить у владельца, не выдавать старый замер за текущий. При исчерпании применимой квоты "
    "остановить соответствующие запуски до подтверждённого сброса. Локальный cache.read + cache.write "
    "показывает нагрузку, не баланс подписки и сам по себе не блокирует запуски."
)


POLICY = """## OAC — модель, бюджет и инструменты

Перед назначением исполнителя читать глобальный context/core/workflows/model-routing.md.
Работа и тесты — GLM по риску, затем ревью GLM-5.4 и исправления. Обязательная
независимая финальная проверка Astra только на чтение; после правок повторить.
Без неё статус review. Sol — по обоснованию с сохранением резерва Astra.
Standard: 55K–100K контекста. Не смешивать контекст, шаги и расход токенов.
Профили провайдеров персональные: если лимиты неизвестны, уточнить у владельца
или согласовать исследование; без автоматического допуска и платной подмены.
MCP по умолчанию выключены. Включать только необходимые для текущей задачи,
проверять доступ у исполнителя и возвращать исходное состояние после работы.
Глобальное переключение только с разрешения и при эксклюзивном доступе.
"""


def render_rules(text):
    """Update a known personal guardrail without publishing the rest of the file."""
    header = POLICY.splitlines()[0]
    if header in text:
        if text.count(header) != 1 or not text.endswith(POLICY):
            raise ValueError("unexpected managed section")
        return text
    lines = text.splitlines(keepends=True)
    prefix = "5. **Бюджетный контроль:**"
    matches = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    if len(matches) != 1:
        raise ValueError("unknown local budget policy")
    i = matches[0]
    if (lines[i].rstrip() != BUDGET_RULE
            and not all(token in lines[i] for token in ("/api/session", "10M", "5 ч"))):
        raise ValueError("changed local budget policy")
    lines[i] = BUDGET_RULE + "\n"
    return "".join(lines) + "\n" + POLICY


def render_role(role, root):
    if (role not in ROLES or not root.is_absolute() or ".." in root.parts
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(root))):
        raise ValueError("expected a known role and literal installation path")
    text = (SOURCE / f"{role}.md").read_text(encoding="utf-8")
    context = str(root / "context")
    text = text.replace(".opencode/context/", context + "/")
    text = text.replace("{context_root}/", context + "/")
    text = text.replace(".opencode/skills/task-management/router.sh",
                        str(root / "skills/task-management/router.sh"))
    text = text.replace("paths.json is loaded via @ reference in frontmatter (auto-imported with this prompt)",
                        f"Read {context}/core/config/paths.json for project and global roots")
    text = text.replace("ContextScout has paths.json loaded via @ reference (knows the context root)",
                        "ContextScout reads the configured roots from paths.json")
    for label, suffix in IDS.items():
        text = text.replace(f'subagent_type="{label}"', f'subagent_type="subagents/{suffix}"')
    return text
