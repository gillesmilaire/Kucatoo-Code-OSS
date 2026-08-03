# Model Harness — Phase 6: Skills Library

> **PRD Series**: Model-Harness  
> **Phase**: 6 — Skills Library  
> **Target Models**: `glm-5.2-code`, `kimi-for-coding`, `kimi-for-coding-highspeed`, `deepseek-v4-pro`, `deepseek-v4-flash`  
> **Status**: Draft v1.0  
> **Estimated Effort**: 3 sprints (6 weeks)  
> **Depends on**: Phase 4 (Memory Systems), Phase 2 (Tool System)

---

## 1. Executive Summary

### 1.1 Problem Statement

Tools are granular (read file, search web), agents are general (ReAct loop). What's missing is **reusable mid-level capabilities** — "skills" that compose tools and memory into higher-level competencies:

- **No skill abstraction**: Every agent rebuilds common patterns from scratch
- **No skill library**: Reusable modules (e.g., "code reviewer", "data analyst") can't be shared
- **No skill composition**: Can't combine "summarize" + "translate" into a composite skill
- **No skill versioning**: Updates to a skill affect all agents using it

### 1.2 Vision

A **Skills Library** — a composable, versioned system of reusable capabilities that agents can load, chain, and share.
import asyncio
### 1.3 Success Metrics

| Metric | Target | Measurement |
|--------|--------|-------------|
| Skill discovery time | < 2 min to find right skill | UX testing |
| Skill reuse rate | > 70% of new agents use existing skills | Registry audit |
| Skill composition success | > 90% | Integration tests |
| Skill isolation (no cross-talk) | 100% | Sandbox testing |

---

## 2. Architecture

```
┌────────────────────────────────────────────────────────────┐
│                    Skills Library Core                       │
│                                                              │
│  ┌──────────────────────────────────────────────────────┐   │
│  │                 SkillRegistry                         │   │
│  │  ┌───────────┐ ┌───────────┐ ┌──────────────────┐   │   │
│  │  │ Skill     │ │ Skill     │ │ Skill            │   │   │
│  │  │ Definition│ │ Version   │ │ Dependency       │   │   │
│  │  │           │ │ Manager   │ │ Resolver         │   │   │
│  │  └───────────┘ └───────────┘ └──────────────────┘   │   │
│  └──────────────────────────────────────────────────────┘   │
│                                                              │
│  ┌──────────────────────────────────────────────────────┐   │
│  │              Skill Types                               │   │
│  │  ┌───────────┐ ┌───────────┐ ┌───────────┐          │   │
│  │  │ Tool Skill│ │ Agent     │ │ Composite │          │   │
│  │  │ (wraps    │ │ Skill     │ │ Skill     │          │   │
│  │  │  tool)    │ │ (prompt + │ │ (chains   │          │   │
│  │  │           │ │  tools)   │ │  skills)  │          │   │
│  │  └───────────┘ └───────────┘ └───────────┘          │   │
    max_steps: int = 15
│  └──────────────────────────────────────────────────────┘   │
│                                                              │
│  ┌──────────────────────────────────────────────────────┐   │
│  │           Built-in Skill Catalog                      │   │
│  │  code_review │ data_analysis │ summarizer │         │   │
│  │  translator  │ file_organizer │ debugger  │         │   │
│  └──────────────────────────────────────────────────────┘   │
│                                                              │
├──────────────────────────────────────────────────────────────┤
│              Phase 2: Tools  │  Phase 4: Memory              │
└──────────────────────────────────────────────────────────────┘
```

---

## 3. Detailed Design

### 3.1 Skill Definition

```python
from dataclasses import dataclass, field
from typing import Optional, Any, Callable
from enum import Enum

class SkillType(str, Enum):
    TOOL = "tool"            # Wraps a single tool
    AGENT = "agent"          # Agent with prompt + tool set
    COMPOSITE = "composite"  # Chains multiple skills
    MEMORY = "memory"        # Memory-based reasoning pattern

@dataclass
class SkillParameter:
    """Parameter schema for a skill."""
    name: str
    type: str  # "string" | "integer" | "boolean" | "file" | "code"
    description: str = ""
    required: bool = True
    default: Any = None

@dataclass
class SkillDefinition:
    """Definition of a reusable skill."""
    id: str
    name: str
    version: str = "1.0.0"
    description: str = ""
    skill_type: SkillType = SkillType.AGENT
    author: str = "system"
    tags: list[str] = field(default_factory=list)
    
    # Parameters
    parameters: list[SkillParameter] = field(default_factory=list)
    
    # For TOOL skills
    tool_name: str = ""
    tool_args_template: dict = field(default_factory=dict)
    
    # For AGENT skills
    system_prompt_template: str = ""
    required_tools: list[str] = field(default_factory=list)
    agent_type: str = "reflective"
    model_preference: Optional[str] = None
    
    # For COMPOSITE skills
    sub_skills: list[str] = field(default_factory=list)  # Skill IDs to compose
    composition_logic: str = "sequential"  # sequential | parallel | conditional
    
    # For MEMORY skills
    memory_query_template: str = ""
    memory_importance_threshold: float = 0.5
    
    # Performance hints
    estimated_tokens: int = 1000
    timeout_sec: int = 60
    cost_category: str = "low"  # low | medium | high
    
    # Examples for few-shot prompting
    examples: list[dict] = field(default_factory=list)
```

### 3.2 Skill Registry

```python
class SkillRegistry:
    """Central registry for discovering and loading skills."""

    def __init__(self, storage_path: str = "skills/"):
        self.storage_path = Path(storage_path)
        self.storage_path.mkdir(parents=True, exist_ok=True)
        self._skills: dict[str, SkillDefinition] = {}
        self._load_catalog()

    def register(self, skill: SkillDefinition) -> str:
        """Register a skill (overwrites if same id+version exists)."""
        key = f"{skill.id}@{skill.version}"
        self._skills[key] = skill
        self._persist(skill)
        return key

    def get(self, skill_id: str, version: Optional[str] = None) -> Optional[SkillDefinition]:
        """Get a skill by ID and optionally version."""
        if version:
            return self._skills.get(f"{skill_id}@{version}")
        
        # Get latest version
        versions = [
            k for k in self._skills.keys()
            if k.startswith(f"{skill_id}@")
        ]
        if not versions:
            return None
            max_steps=skill.max_steps,  # Separate field for step budget
        versions.sort(key=lambda x: [int(p) for p in x.split("@")[1].split(".")], reverse=True)

    def search(
        self,
        query: str = "",
        tags: Optional[list[str]] = None,
        skill_type: Optional[SkillType] = None,
        limit: int = 10,
    ) -> list[SkillDefinition]:
        """Search skills by text, tags, or type."""
        results = []
        for skill in self._skills.values():
            score = 0
            
            if query:
                if query.lower() in skill.name.lower():
                    score += 10
                if query.lower() in skill.description.lower():
                    score += 5
                for tag in skill.tags:
                    if query.lower() in tag.lower():
                        score += 3
            
            if tags and not any(t in skill.tags for t in tags):
                continue
            if skill_type and skill.skill_type != skill_type:
                continue
            
            results.append((score, skill))
        
        # Sort by score, then by version
        results.sort(key=lambda x: (-x[0], x[1].version), reverse=False)
        return [s for _, s in results[:limit]]

    def list_by_tag(self, tag: str) -> list[SkillDefinition]:
        """List all skills with a specific tag."""
        return [s for s in self._skills.values() if tag in s.tags]

    def get_dependencies(self, skill_id: str, version: str) -> list[str]:
        """Get all transitive skill dependencies."""
        deps = set()
        skill = self.get(skill_id, version)
        if not skill:
            return []
        
        for sub_id in skill.sub_skills:
            deps.add(sub_id)
            sub_skill = self.get(sub_id)
            if sub_skill:
                deps.update(self.get_dependencies(sub_skill.id, sub_skill.version))
        
        return list(deps)

    def _load_catalog(self):
        """Load all skill files from storage."""
        for filepath in self.storage_path.glob("*.yaml"):
            try:
                import yaml
                data = yaml.safe_load(filepath.read_text())
                skill = self._yaml_to_skill(data)
                key = f"{skill.id}@{skill.version}"
                self._skills[key] = skill
            except Exception as e:
                print(f"Failed to load skill {filepath}: {e}")

    def _persist(self, skill: SkillDefinition):
        filepath = self.storage_path / f"{skill.id}@v{skill.version}.yaml"
        data = self._skill_to_yaml(skill)
        import yaml
        filepath.write_text(yaml.dump(data, default_flow_style=False))

    def _yaml_to_skill(self, data: dict) -> SkillDefinition:
        sd = data["skill"]
        return SkillDefinition(
            id=sd["id"],
            name=sd["name"],
            version=sd.get("version", "1.0.0"),
            description=sd.get("description", ""),
            skill_type=SkillType(sd.get("type", "agent")),
            author=sd.get("author", "system"),
            tags=sd.get("tags", []),
            parameters=[SkillParameter(**p) for p in sd.get("parameters", [])],
            tool_name=sd.get("tool_name", ""),
            tool_args_template=sd.get("tool_args_template", {}),
            system_prompt_template=sd.get("system_prompt_template", ""),
            required_tools=sd.get("required_tools", []),
            agent_type=sd.get("agent_type", "reflective"),
            model_preference=sd.get("model_preference"),
            sub_skills=sd.get("sub_skills", []),
            composition_logic=sd.get("composition_logic", "sequential"),
            memory_query_template=sd.get("memory_query_template", ""),
            timeout_sec=sd.get("timeout_sec", 60),
            cost_category=sd.get("cost_category", "low"),
            examples=sd.get("examples", []),
        )

    def _skill_to_yaml(self, skill: SkillDefinition) -> dict:
        return {
            "skill": {
                "id": skill.id,
                "name": skill.name,
                "version": skill.version,
                "description": skill.description,
                "type": skill.skill_type.value,
                "author": skill.author,
                "tags": skill.tags,
                "parameters": [
                    {"name": p.name, "type": p.type, "description": p.description,
                     "required": p.required, "default": p.default}
                    for p in skill.parameters
                ],
                "tool_name": skill.tool_name,
                "tool_args_template": skill.tool_args_template,
                "system_prompt_template": skill.system_prompt_template,
                "required_tools": skill.required_tools,
                "agent_type": skill.agent_type,
                "model_preference": skill.model_preference,
                "sub_skills": skill.sub_skills,
                "composition_logic": skill.composition_logic,
                "timeout_sec": skill.timeout_sec,
                "cost_category": skill.cost_category,
                "examples": skill.examples,
            }
        }
```

### 3.3 Skill Executor

```python
class SkillExecutor:
    """Executes skills, resolving dependencies and composing results."""

    def __init__(
        self,
        registry: SkillRegistry,
        harness: "ModelHarness",
        tool_registry: "ToolRegistry",
        tool_executor: "ToolExecutor",
            max_steps=skill.max_steps,  # Separate field for step budget
        memory_manager: Optional["MemoryManager"] = None,
    ):
        self.registry = registry
        self.harness = harness
        self.tools = tool_registry
        self.executor = tool_executor
        self.agents = agent_registry
        self.memory = memory_manager

    async def execute(
        self,
        skill_id: str,
        params: dict,
        version: Optional[str] = None,
        context: Optional[dict] = None,
    ) -> dict:
        """Execute a skill with the given parameters."""
        skill = self.registry.get(skill_id, version)
        if not skill:
            raise ValueError(f"Skill '{skill_id}' not found")

        # Validate parameters
        self._validate_params(skill, params)

        # Merge with context
        resolved_params = {**params, **(context or {})}

        if skill.skill_type == SkillType.TOOL:
            return await self._execute_tool_skill(skill, resolved_params)
        elif skill.skill_type == SkillType.AGENT:
            return await self._execute_agent_skill(skill, resolved_params)
        elif skill.skill_type == SkillType.COMPOSITE:
            return await self._execute_composite_skill(skill, resolved_params)
        elif skill.skill_type == SkillType.MEMORY:
            return await self._execute_memory_skill(skill, resolved_params)
        else:
            raise ValueError(f"Unknown skill type: {skill.skill_type}")

    async def _execute_tool_skill(
        self, skill: SkillDefinition, params: dict
    ) -> dict:
        """Execute a tool skill: wrap a single tool with resolved args."""
        tool = self.tools.get(skill.tool_name)
        if not tool:
            raise ValueError(f"Tool '{skill.tool_name}' not found for skill '{skill.id}'")

        # Resolve template args
        resolved_args = {}
        for key, template in skill.tool_args_template.items():
            from jinja2 import Template
            resolved_args[key] = Template(template).render(params)

        result = await self.executor.execute(tool, resolved_args)
        return result

    async def _execute_agent_skill(
        self, skill: SkillDefinition, params: dict
    ) -> dict:
        """Execute an agent skill: run an agent with skill's prompt + tools."""
        from jinja2 import Template

        # Resolve system prompt
        system_prompt = Template(skill.system_prompt_template).render(params)

        # Ensure required tools are registered
        for tool_name in skill.required_tools:
            if not self.tools.get(tool_name):
                raise ValueError(f"Required tool '{tool_name}' not available for skill '{skill.id}'")

        # Format examples as few-shot
        few_shot = ""
        for ex in skill.examples[:3]:  # Max 3 examples
            few_shot += f"\nExample:\nInput: {ex.get('input', '')}\nOutput: {ex.get('output', '')}\n"
        
        prompt = params.get("input", "")
        if few_shot:
            prompt = f"Here are examples of how this skill works:\n{few_shot}\n\nNow process this input:\n{prompt}"
        
        # Create agent and run
        agent = self.agents.create(
            agent_type=skill.agent_type,
            harness=self.harness,
            tool_registry=self.tools,
            tool_executor=self.executor,
            system_prompt=system_prompt,
            model_id=skill.model_preference,
            max_steps=skill.timeout_sec // 10,  # Rough step budget
        )

        final_output = None
        async for step in agent.run(prompt):
            if step.status == "completed":
                final_output = step.output

        return {
            "output": final_output,
            "steps": len(agent.state.steps) if agent.state else 0,
            "skill_id": skill.id,
        }

    async def _execute_composite_skill(
        self, skill: SkillDefinition, params: dict
    ) -> dict:
        """Execute a composite skill: chain sub-skills."""
        results = {}
        current_params = dict(params)

        if skill.composition_logic == "sequential":
            for sub_id in skill.sub_skills:
                result = await self.execute(sub_id, current_params)
                results[sub_id] = result
                # Pass output as input to next skill
                if result.get("output"):
                    current_params["previous_output"] = result["output"]
                    current_params["input"] = result["output"]

        elif skill.composition_logic == "parallel":
            tasks = [
                self.execute(sub_id, params)
                for sub_id in skill.sub_skills
            ]
            sub_results = await asyncio.gather(*tasks, return_exceptions=True)
            for i, sub_id in enumerate(skill.sub_skills):
                r = sub_results[i]
                results[sub_id] = r if not isinstance(r, Exception) else {"error": str(r)}

        return {
            "composite_output": results,
            "composition_logic": skill.composition_logic,
        }

    async def _execute_memory_skill(
        self, skill: SkillDefinition, params: dict
    ) -> dict:
        """Execute a memory skill: recall patterns from memory."""
        if not self.memory:
            return {"error": "Memory system not available"}

        from jinja2 import Template
        query = Template(skill.memory_query_template).render(params)

        items = await self.memory.recall(
            query=query,
            top_k=5,
            agent_id=params.get("agent_id"),
            user_id=params.get("user_id"),
        )

        return {
            "memories": [
                {"content": m.content, "importance": m.importance, "timestamp": m.timestamp.isoformat()}
                for m in items
            ],
            "count": len(items),
        }

    def _validate_params(self, skill: SkillDefinition, params: dict):
        """Validate required parameters are present."""
        for param in skill.parameters:
            if param.required and param.name not in params:
                raise ValueError(
                    f"Required parameter '{param.name}' missing for skill '{skill.id}'"
                )
```

### 3.4 Built-in Skill Catalog

```yaml
# skills/code-reviewer@v1.yaml
skill:
  id: "code-reviewer"
  name: "Code Reviewer"
  version: "1.0.0"
  description: "Review code for quality, bugs, security, and performance issues"
  type: "agent"
  author: "system"
  tags: ["code", "review", "quality"]
  parameters:
    - name: "filepath"
      type: "string"
      description: "Path to the file to review"
      required: true
    - name: "focus"
      type: "string"
      description: "Review focus: all | security | performance | style"
      default: "all"
  required_tools: ["read_file"]
  system_prompt_template: |
    You are a senior code reviewer. Review the file at {{ filepath }}.
    Focus area: {{ focus }}
    
    Check for:
    - Logic errors and bugs
    - Security vulnerabilities (SQL injection, XSS, path traversal)
    - Performance issues (N+1 queries, memory leaks)
    - Code style and maintainability
    - Missing error handling
    - Test coverage gaps
    
    Provide specific line numbers and suggested fixes.
  agent_type: "reflective"
  model_preference: "deepseek-v4-pro"
  cost_category: "medium"
  examples:
    - input: "filepath: app.py, focus: security"
      output: "Found 3 security issues: Line 42 (SQL injection), Line 88 (path traversal)..."

---

# skills/summarizer@v1.yaml
skill:
  id: "summarizer"
  name: "Text Summarizer"
  version: "1.0.0"
  description: "Summarize long text into concise key points"
  type: "agent"
  author: "system"
  tags: ["text", "summary", "nlp"]
  parameters:
    - name: "text"
      type: "string"
      description: "Text to summarize"
      required: true
    - name: "max_length"
      type: "integer"
      description: "Maximum summary length in words"
      default: 200
    - name: "format"
      type: "string"
      description: "Output format: paragraph | bullet | structured"
      default: "bullet"
  system_prompt_template: |
    Summarize the following text in {{ format }} format.
    Maximum {{ max_length }} words.
    Focus on key facts, decisions, and action items.
    
    Text:
    {{ text }}
    
    Summary:
  agent_type: "react"
  model_preference: "GLM-5.2"
  cost_category: "low"

---

# skills/data-analyst@v1.yaml
skill:
  id: "data-analyst"
  name: "Data Analyst"
  version: "1.0.0"
  description: "Analyze data files and produce insights with charts"
  type: "agent"
  author: "system"
  tags: ["data", "analysis", "csv", "statistics"]
  parameters:
    - name: "filepath"
      type: "string"
      description: "Path to CSV or JSON data file"
      required: true
    - name: "questions"
      type: "string"
      description: "Specific questions to answer (comma-separated)"
      default: "summary statistics, trends, outliers"
  required_tools: ["read_file", "execute_python"]
  system_prompt_template: |
    You are a data analyst. Analyze the file '{{ filepath }}'.
    Answer these questions: {{ questions }}
    
    Use Python (execute_python tool) for:
    - Loading and parsing the data
    - Computing statistics
    - Generating visualizations
    Use read_file to examine the data structure first.
    
    Provide clear insights with specific numbers.
  agent_type: "reflective"
  model_preference: "deepseek-v4-pro"
  cost_category: "medium"

---

# skills/file-organizer@v1.yaml
skill:
  id: "file-organizer"
  name: "File Organizer"
  version: "1.0.0"
  description: "Organize files in a directory by type, date, or custom rules"
  type: "composite"
  author: "system"
  tags: ["filesystem", "organization"]
  parameters:
    - name: "directory"
      type: "string"
      description: "Directory to organize"
      required: true
    - name: "strategy"
      type: "string"
      description: "Organization strategy: type | date | size | custom"
      default: "type"
  sub_skills: ["list-files", "categorize-files", "move-files"]
  composition_logic: "sequential"
```

### 3.5 Agent Skill Loading

```python
class SkillAwareAgent(ReflectiveAgent):
    """Agent that can load and use skills dynamically."""

    def __init__(self, *args, skill_registry: Optional[SkillRegistry] = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.skills = skill_registry or SkillRegistry()
        self._loaded_skills: list[SkillDefinition] = []

    async def load_skill(self, skill_id: str, version: Optional[str] = None):
        """Load a skill into this agent's toolbox."""
        skill = self.skills.get(skill_id, version)
        if not skill:
            raise ValueError(f"Skill '{skill_id}' not found")
        
        self._loaded_skills.append(skill)
        
        # Register required tools if not already
        for tool_name in skill.required_tools:
            if not self.tools.get(tool_name):
                # Auto-register system tools
                pass
        
        # Augment system prompt with skill description
        skill_desc = f"\n\n## Skill: {skill.name} v{skill.version}\n{skill.description}"
        if skill.parameters:
            skill_desc += "\nParameters:\n"
            for p in skill.parameters:
                skill_desc += f"  - {p.name} ({p.type}): {p.description}\n"
        self.system_prompt += skill_desc

    async def run_with_skill(
        self, skill_id: str, params: dict, **kwargs
    ) -> AsyncIterator[AgentStep]:
        """Load a skill and run it immediately."""
        skill = self.skills.get(skill_id)
        if not skill:
            raise ValueError(f"Skill '{skill_id}' not found")
        
        executor = SkillExecutor(
            registry=self.skills,
            harness=self.harness,
            tool_registry=self.tools,
            tool_executor=self.executor,
            agent_registry=self.agents,
        )
        
        result = await executor.execute(skill_id, params)
        
        yield AgentStep(
            step_number=1,
            thought=f"Executing skill: {skill.name}",
            action=skill_id,
            action_input=params,
            observation=str(result),
            status=AgentStatus.COMPLETED,
            output=str(result.get("output", result)),
        )
```

---

## 4. Implementation Plan

### Sprint 1: Skill Definition & Registry (Weeks 1–2)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `SkillDefinition` + `SkillParameter` dataclasses | Dev | 4 | Data models |
| `SkillRegistry` with CRUD operations | Dev | 6 | Registry |
| YAML skill catalog loader | Dev | 4 | File persistence |
| Skill search (text, tags, type) | Dev | 4 | Discovery |
| Version resolution (latest, specific) | Dev | 3 | Versioning |

### Sprint 2: Skill Execution Engine (Weeks 3–4)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `SkillExecutor` with all 4 skill types | TL | 10 | Execution engine |
| Tool skill execution | Dev | 3 | Phase 2 bridge |
| Agent skill execution | Dev | 5 | Phase 3 bridge |
| Composite skill (sequential) | Dev | 4 | Chaining |
| Composite skill (parallel) | Dev | 4 | asyncio fan-out |
| Memory skill execution | Dev | 3 | Phase 4 bridge |

### Sprint 3: Built-in Skills & Integration (Weeks 5–6)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `code-reviewer` skill | Dev | 6 | Skill + tests |
| `summarizer` skill | Dev | 3 | Skill + tests |
| `data-analyst` skill | Dev | 8 | Skill + tests |
| `file-organizer` composite skill | Dev | 5 | Skill + tests |
| `SkillAwareAgent` integration | TL | 6 | Phase 3 integration |
| Skill developer guide + docs | TL | 6 | Documentation |
| E2E tests for all built-in skills | Dev | 8 | Integration tests |

---

## 5. Skill Authoring Guide

### 5.1 Creating a Skill

```yaml
# steps/create-skill.yaml
1. Choose a skill type:
   - tool: Wrapping an existing tool (simplest)
   - agent: Custom prompt + tools (most flexible)
   - composite: Chain existing skills (composition)
   - memory: Pattern-based recall

2. Define parameters:
   - What inputs does the skill need?
   - Which are required vs optional?
   - What types are they?

3. Write the prompt template (for agent skills):
   - Be specific about behavior
   - Include constraints
   - Reference parameters via {{ param_name }}

4. Specify tools:
   - Which tools does the skill use?
   - Are they always needed or conditional?

5. Add examples (for few-shot prompting):
   - 1-3 examples showing input → output
   - Cover edge cases

6. Set performance hints:
   - estimated_tokens: for context window planning
   - timeout_sec: prevent runaway execution
   - model_preference: best model for this task
```

### 5.2 Naming Conventions

| Pattern | Example | Description |
|---------|---------|-------------|
| `{domain}-{action}` | `code-reviewer` | Domain-specific action |
| `{verb}-{object}` | `summarize-text` | Action-oriented |
| `{data-type}-{operation}` | `csv-analyzer` | Data-focused |

---

## 6. Risks & Mitigations

| Risk | Probability | Impact | Mitigation |
|------|-----------|--------|------------|
| Skill conflicts (same id, different versions) | Medium | Medium | Semantic versioning; explicit version pinning |
| Composite skill infinite recursion | Low | High | Max composition depth = 5; circular dependency detection |
| Skill prompt injection via parameters | Medium | High | Sanitize user-provided parameters; template safety |
| Skill performance varies by model | High | Medium | model_preference hint; automatic testing on multiple models |
| Skill catalog becomes unmaintainable | Medium | Medium | Automated skill testing; deprecation policy; archive unused skills |

## 8. Acceptance Criteria

### Skill Definition & Registration
- [ ] **AC-6.1**: `SkillRegistry.register(skill_def)` persists to filesystem; `SkillRegistry.get(skill_id)` returns identical definition after process restart
- [ ] **AC-6.2**: Two skills with same id but different versions ("1.0.0", "1.1.0") → both stored; `get(id)` without version returns latest
- [ ] **AC-6.3**: `SkillRegistry.search(query="code", tags=["review"])` returns skills matching BOTH criteria, sorted by relevance score
- [ ] **AC-6.4**: `SkillRegistry.deregister(skill_id, version="1.0.0")` removes only that version; other versions remain

### Skill Types
- [ ] **AC-6.5**: TOOL skill wraps Phase 2 tool `code_executor` → `skill.execute()` calls tool correctly with rendered parameters
- [ ] **AC-6.6**: AGENT skill with `system_prompt_template` and `required_tools` → creates Phase 3 agent with injected prompt and tool set
- [ ] **AC-6.7**: COMPOSITE skill chains `summarize` → `translate` → result of summarize becomes input to translate; both skills execute in order
- [ ] **AC-6.8**: COMPOSITE skill with `composition_logic="parallel"` executes sub-skills concurrently; total time ≈ max(sub_skill_times)
- [ ] **AC-6.9**: MEMORY skill queries Phase 4 `MemoryManager` with rendered `memory_query_template`; returns relevant LTM items as context

### Skill Composition & Depth
- [ ] **AC-6.10**: Skill A → Skill B → Skill C (depth 3) executes correctly; all intermediate results passed through
- [ ] **AC-6.11**: Composition depth = 6 → rejected with error "Max composition depth exceeded (max=5)"
- [ ] **AC-6.12**: Circular dependency: Skill X depends on Skill Y which depends on Skill X → `DependencyResolver` detects cycle, rejects with clear error

### Versioning
- [ ] **AC-6.13**: Skill v1.0.0 → register v1.1.0 with modified prompt template → existing agents using v1.0.0 continue using v1.0.0 (no breaking change)
- [ ] **AC-6.14**: Skill v1.1.0 marked `deprecated=True` → `get(skill_id)` returns latest non-deprecated version; deprecated version only returned when version explicitly requested
- [ ] **AC-6.15**: `SkillRegistry.rollback(skill_id)` reverts to previous version; any agent loading `skill_id` after rollback uses reverted version

### Security & Isolation
- [ ] **AC-6.16**: Skill with `tool_name="exec_python"` and untrusted `tool_args_template` → sandbox enforces no network, no file writes outside workspace
- [ ] **AC-6.17**: Skill prompt template with `{{ user_input }}` containing `{{ 7*7 }}` → rendered literally (escaping active), not evaluated as Jinja2 expression
- [ ] **AC-6.18**: Code-signed skill (SHA256 hash in registry) → tampered file detected at load time; load rejected with verification failure

### Skill Execution
- [ ] **AC-6.19**: `skill.execute(params)` with valid params → returns `SkillResult(success=True, output=...)`; `output` matches expected schema
- [ ] **AC-6.20**: `skill.execute(params)` with missing required param → returns `SkillResult(success=False, error="Missing required parameter: {name}")`
- [ ] **AC-6.21**: Skill execution exceeds `timeout_sec=5` → cancelled; `SkillResult(success=False, error="Timeout after 5s")`

### Skill Catalog & Discovery
- [ ] **AC-6.22**: `SkillRegistry.list(skill_type="tool")` returns all TOOL skills; `skill_type="agent"` returns all AGENT skills
- [ ] **AC-6.23**: Built-in catalog includes at minimum: `code_review`, `summarizer`, `translator`, `data_analysis`, `debugger`, `file_organizer`
- [ ] **AC-6.24**: Custom skill registered → immediately searchable and usable; no restart required

### Integration Handoff
- [ ] **AC-6.25**: Agent (Phase 3) loads skill via `SkillRegistry.get("code_review")` → skill's prompt template injected into agent's system prompt; skill's tools added to agent's tool set
- [ ] **AC-6.26**: Workflow (Phase 5) step references skill by id → workflow engine resolves via `SkillRegistry`, executes with context variables

---

---

*End of Phase 6 PRD. Next: Phase 7 — Domain Adaptation.*
