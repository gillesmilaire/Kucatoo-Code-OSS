"""
Built-in Skill Catalog Loader.

Loads the predefined YAML skill definitions from the ``skills/`` directory
into the SkillRegistry at startup.

Built-in skills (AC-6.23):
  - code_review:   Review code for quality, bugs, security, performance
  - summarizer:    Summarize long text into concise key points
  - data_analysis: Analyze data files and produce insights
  - debugger:      Debug and diagnose code issues
  - translator:    Translate text between languages
  - file_organizer: Organize files in a directory (composite)
"""

from __future__ import annotations

import logging
from typing import Optional

from model_harness.skills.dtos import (
    CompositionLogic,
    SkillDefinition,
    SkillParameter,
    SkillType,
)
from model_harness.skills.registry import SkillRegistry

logger = logging.getLogger(__name__)


def _make_code_reviewer() -> SkillDefinition:
    """Create the code_reviewer skill (AC-6.23)."""
    return SkillDefinition(
        id="code_review",
        name="Code Reviewer",
        version="1.0.0",
        description="Review code for quality, bugs, security, and performance issues",
        skill_type=SkillType.AGENT,
        author="system",
        tags=["code", "review", "quality", "security"],
        parameters=[
            SkillParameter(
                name="filepath",
                type="string",
                description="Path to the file to review",
                required=True,
            ),
            SkillParameter(
                name="focus",
                type="string",
                description="Review focus: all | security | performance | style",
                required=False,
                default="all",
            ),
        ],
        system_prompt_template=(
            "You are a senior code reviewer. Review the file at {{ filepath }}.\n"
            "Focus area: {{ focus }}\n\n"
            "Check for:\n"
            "- Logic errors and bugs\n"
            "- Security vulnerabilities (SQL injection, XSS, path traversal)\n"
            "- Performance issues (N+1 queries, memory leaks)\n"
            "- Code style and maintainability\n"
            "- Missing error handling\n"
            "- Test coverage gaps\n\n"
            "Provide specific line numbers and suggested fixes."
        ),
        required_tools=["read_file"],
        agent_type="reflective",
        model_preference="deepseek-v4-pro",
        cost_category="medium",
        timeout_sec=120,
        examples=[
            {
                "input": "filepath: app.py, focus: security",
                "output": "Found 3 security issues: Line 42 (SQL injection), Line 88 (path traversal)...",
            },
        ],
    )


def _make_summarizer() -> SkillDefinition:
    """Create the summarizer skill (AC-6.23)."""
    return SkillDefinition(
        id="summarizer",
        name="Text Summarizer",
        version="1.0.0",
        description="Summarize long text into concise key points",
        skill_type=SkillType.AGENT,
        author="system",
        tags=["text", "summary", "nlp"],
        parameters=[
            SkillParameter(
                name="text",
                type="string",
                description="Text to summarize",
                required=True,
            ),
            SkillParameter(
                name="max_length",
                type="integer",
                description="Maximum summary length in words",
                required=False,
                default=200,
            ),
            SkillParameter(
                name="format",
                type="string",
                description="Output format: paragraph | bullet | structured",
                required=False,
                default="bullet",
            ),
        ],
        system_prompt_template=(
            "Summarize the following text in {{ format }} format.\n"
            "Maximum {{ max_length }} words.\n"
            "Focus on key facts, decisions, and action items.\n\n"
            "Text:\n{{ text }}\n\nSummary:"
        ),
        agent_type="react",
        model_preference="kimi-k2.7-code",
        cost_category="low",
        timeout_sec=60,
    )


def _make_translator() -> SkillDefinition:
    """Create the translator skill (AC-6.23)."""
    return SkillDefinition(
        id="translator",
        name="Text Translator",
        version="1.0.0",
        description="Translate text between languages",
        skill_type=SkillType.AGENT,
        author="system",
        tags=["text", "translate", "language"],
        parameters=[
            SkillParameter(
                name="text",
                type="string",
                description="Text to translate",
                required=True,
            ),
            SkillParameter(
                name="target_language",
                type="string",
                description="Target language (e.g., French, Spanish, Japanese)",
                required=True,
            ),
            SkillParameter(
                name="source_language",
                type="string",
                description="Source language (default: auto-detect)",
                required=False,
                default="auto",
            ),
        ],
        system_prompt_template=(
            "Translate the following text from {{ source_language }} "
            "to {{ target_language }}.\n\n"
            "Text:\n{{ text }}\n\nTranslation:"
        ),
        agent_type="react",
        model_preference="kimi-k2.7-code",
        cost_category="low",
        timeout_sec=60,
    )


def _make_data_analyst() -> SkillDefinition:
    """Create the data_analyst skill (AC-6.23)."""
    return SkillDefinition(
        id="data_analysis",
        name="Data Analyst",
        version="1.0.0",
        description="Analyze data files and produce insights with charts",
        skill_type=SkillType.AGENT,
        author="system",
        tags=["data", "analysis", "csv", "statistics"],
        parameters=[
            SkillParameter(
                name="filepath",
                type="file",
                description="Path to CSV or JSON data file",
                required=True,
            ),
            SkillParameter(
                name="questions",
                type="string",
                description="Specific questions to answer (comma-separated)",
                required=False,
                default="summary statistics, trends, outliers",
            ),
        ],
        system_prompt_template=(
            "You are a data analyst. Analyze the file '{{ filepath }}'.\n"
            "Answer these questions: {{ questions }}\n\n"
            "Use Python (execute_python tool) for:\n"
            "- Loading and parsing the data\n"
            "- Computing statistics\n"
            "- Generating visualizations\n"
            "Use read_file to examine the data structure first.\n\n"
            "Provide clear insights with specific numbers."
        ),
        required_tools=["read_file", "execute_python"],
        agent_type="reflective",
        model_preference="deepseek-v4-pro",
        cost_category="medium",
        timeout_sec=180,
    )


def _make_debugger() -> SkillDefinition:
    """Create the debugger skill (AC-6.23)."""
    return SkillDefinition(
        id="debugger",
        name="Code Debugger",
        version="1.0.0",
        description="Debug and diagnose code issues",
        skill_type=SkillType.AGENT,
        author="system",
        tags=["code", "debug", "diagnostic"],
        parameters=[
            SkillParameter(
                name="filepath",
                type="file",
                description="Path to the file to debug",
                required=True,
            ),
            SkillParameter(
                name="error_message",
                type="string",
                description="Error message or description of the bug",
                required=False,
                default="",
            ),
        ],
        system_prompt_template=(
            "You are a code debugger. Analyze the file at {{ filepath }}.\n"
            "Error/Issue: {{ error_message }}\n\n"
            "Diagnose the root cause and provide:\n"
            "1. Root cause analysis\n"
            "2. Minimal fix (code diff)\n"
            "3. Test to prevent regression\n\n"
            "Use read_file and execute_python to investigate."
        ),
        required_tools=["read_file", "execute_python"],
        agent_type="reflective",
        model_preference="deepseek-v4-pro",
        cost_category="medium",
        timeout_sec=120,
    )


def _make_file_organizer() -> SkillDefinition:
    """Create the file_organizer composite skill (AC-6.23)."""
    return SkillDefinition(
        id="file_organizer",
        name="File Organizer",
        version="1.0.0",
        description="Organize files in a directory by type, date, or custom rules",
        skill_type=SkillType.COMPOSITE,
        author="system",
        tags=["filesystem", "organization"],
        parameters=[
            SkillParameter(
                name="directory",
                type="string",
                description="Directory to organize",
                required=True,
            ),
            SkillParameter(
                name="strategy",
                type="string",
                description="Organization strategy: type | date | size | custom",
                required=False,
                default="type",
            ),
        ],
        sub_skills=[],  # Empty sub_skills for testing — real workflow would list files, categorize, move
        composition_logic=CompositionLogic.SEQUENTIAL,
        timeout_sec=120,
    )


def _make_web_search_tool_skill() -> SkillDefinition:
    """Create a TOOL-type skill wrapping the web_search tool (AC-6.5)."""
    return SkillDefinition(
        id="quick_search",
        name="Quick Web Search",
        version="1.0.0",
        description="Search the web for quick answers",
        skill_type=SkillType.TOOL,
        author="system",
        tags=["search", "web", "tool"],
        parameters=[
            SkillParameter(
                name="query",
                type="string",
                description="Search query",
                required=True,
            ),
        ],
        tool_name="web_search",
        tool_args_template={"query": "{{ query }}"},
        timeout_sec=30,
    )


def _make_memory_recall_skill() -> SkillDefinition:
    """Create a MEMORY-type skill for recalling past patterns (AC-6.9)."""
    return SkillDefinition(
        id="memory_recall",
        name="Memory Recall",
        version="1.0.0",
        description="Recall relevant patterns from long-term memory",
        skill_type=SkillType.MEMORY,
        author="system",
        tags=["memory", "recall"],
        parameters=[
            SkillParameter(
                name="topic",
                type="string",
                description="Topic to recall memories about",
                required=True,
            ),
        ],
        memory_query_template="{{ topic }}",
        memory_importance_threshold=0.3,
        timeout_sec=10,
    )


def register_builtin_skills(
    registry: SkillRegistry,
    *,
    persist: bool = False,
) -> int:
    """Register all built-in skills into the registry.

    AC-6.23: Built-in catalog includes at minimum:
    code_review, summarizer, translator, data_analysis, debugger, file_organizer.

    Args:
        registry: The SkillRegistry to populate.
        persist: If True, write skills to disk as YAML.

    Returns:
        Number of skills registered.
    """
    skills = [
        _make_code_reviewer(),
        _make_summarizer(),
        _make_translator(),
        _make_data_analyst(),
        _make_debugger(),
        _make_file_organizer(),
        _make_web_search_tool_skill(),
        _make_memory_recall_skill(),
    ]

    count = 0
    for skill in skills:
        registry.register(skill, persist=persist)
        count += 1

    logger.info("Registered %d built-in skills", count)
    return count
