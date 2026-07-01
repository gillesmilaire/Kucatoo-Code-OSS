# Model Harness — Phase 8: User Personalization

> **PRD Series**: Model-Harness  
> **Phase**: 8 — User Personalization  
> **Target Models**: GLM 5.2 (user modeling), DeepSeek V4 Pro (preference learning), Kimi 2.7 Code (integration)  
> **Status**: Draft v1.0  
> **Estimated Effort**: 3–4 sprints (6–8 weeks)  
> **Depends on**: Phase 4 (Memory Systems), Phase 6 (Skills Library), Phase 7 (Domain Adaptation)

---

## 1. Executive Summary

### 1.1 Problem Statement

Every user gets the same generic experience:

- **No preference learning**: Model doesn't adapt to user's coding style, tone, or depth preference
- **No user memory**: Past interactions are lost between sessions
- **No personal skills**: Users can't create custom shortcuts or automations
- **No usage analytics**: No insight into which models/settings work best for each user
- **No collaboration**: User A's learnings don't benefit User B (with permission)

### 1.2 Vision

A **User Personalization Layer** that creates a unique, adapting experience for each user through:

- **User profiles**: Configurable preferences, style, and behavior settings
- **Preference learning**: Implicit adaptation based on user feedback and corrections
- **Personal memory**: User-specific LTM with cross-session recall
- **Personal skills**: User-created custom skills and shortcuts
- **Usage analytics**: Insight into user patterns for optimization
- **Collaborative filtering**: Learn from similar users (opt-in)

### 1.3 Success Metrics

| Metric | Target | Measurement |
|--------|--------|-------------|
| User satisfaction score | +40% vs. generic | Post-interaction ratings |
| Preference adoption rate | > 60% of users customize | Profile settings changes |
| Cross-session recall relevance | > 80% | User rates "remembered" context as relevant |
| Personal skill creation | > 20% of users create 1+ skills | Registry audit |
| Time-to-personalization | < 5 interactions | Session count to stable preferences |

---

## 2. Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                User Personalization Layer                      │
│                                                                │
│  ┌────────────────────────────────────────────────────────┐   │
│  │               User Profile Manager                      │   │
│  │  ┌───────────┐ ┌───────────┐ ┌────────────────┐       │   │
│  │  │ Profile   │ │ Preference│ │ Style          │       │   │
│  │  │ Storage   │ │ Engine    │ │ Configuration  │       │   │
│  │  └───────────┘ └───────────┘ └────────────────┘       │   │
│  └────────────────────────────────────────────────────────┘   │
│                                                                │
│  ┌────────────────────────────────────────────────────────┐   │
│  │           Preference Learning Engine                     │   │
│  │  ┌───────────┐ ┌───────────┐ ┌────────────────┐       │   │
│  │  │ Feedback  │ │ Implicit  │ │ Collaborative  │       │   │
│  │  │ Collector │ │ Learner   │ │ Filter         │       │   │
│  │  └───────────┘ └───────────┘ └────────────────┘       │   │
│  └────────────────────────────────────────────────────────┘   │
│                                                                │
│  ┌────────────────────────────────────────────────────────┐   │
│  │           Personal Memory & Skills                       │   │
│  │  ┌───────────┐ ┌───────────┐ ┌────────────────┐       │   │
│  │  │ User LTM  │ │ Personal  │ │ Usage          │       │   │
│  │  │ (filtered)│ │ Skills    │ │ Analytics      │       │   │
│  │  └───────────┘ └───────────┘ └────────────────┘       │   │
│  └────────────────────────────────────────────────────────┘   │
│                                                                │
├────────────────────────────────────────────────────────────────┤
│    Phase 4: Memory  │  Phase 6: Skills  │  Phase 7: Domain    │
└────────────────────────────────────────────────────────────────┘
```

---

## 3. Detailed Design

### 3.1 User Profile

```python
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Any

@dataclass
class UserPreferences:
    """User-specific behavior preferences."""
    
    # Communication style
    tone: str = "professional"  # professional | casual | technical | concise
    detail_level: str = "balanced"  # brief | balanced | thorough
    response_format: str = "auto"  # auto | text | bullet | code_first
    
    # Code preferences
    code_style: str = "python_pep8"  # python_pep8 | js_standard | custom
    test_first: bool = False
    include_comments: bool = True
    preferred_language: str = "python"
    
    # Model preferences
    preferred_model: str = ""  # Empty = auto-select
    creativity: float = 0.0  # -1.0 (conservative) to +1.0 (creative)
    max_tokens_per_response: int = 4096
    
    # Knowledge preferences
    knowledge_depth: str = "expert"  # beginner | intermediate | expert
    include_examples: bool = True
    cite_sources: bool = True
    
    # Interaction preferences
    auto_execute_code: bool = False  # Ask before executing
    confirmation_for_writes: bool = True
    show_token_usage: bool = False

@dataclass
class UserProfile:
    """Complete user profile."""
    user_id: str
    name: str = ""
    email: str = ""
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    
    # Preferences
    preferences: UserPreferences = field(default_factory=UserPreferences)
    
    # Domains
    active_domains: list[str] = field(default_factory=lambda: ["software_engineering"])
    domain_proficiencies: dict[str, float] = field(default_factory=dict)  # domain → 0..1
    
    # Model usage
    model_usage_history: list[dict] = field(default_factory=list)
    model_ratings: dict[str, float] = field(default_factory=dict)  # model_id → avg rating
    
    # Skills
    custom_skills: list[str] = field(default_factory=list)  # Skill IDs the user created
    favorite_skills: list[str] = field(default_factory=list)
    skill_usage_count: dict[str, int] = field(default_factory=dict)
    
    # Memory
    memory_importance_bias: float = 0.0  # Boost/penalty for user's memory importance
    
    # Collaboration
    opt_in_collaborative: bool = False
    collaboration_group: str = ""
    
    # Feature flags
    enabled_features: list[str] = field(default_factory=lambda: ["agents", "tools", "workflows"])
```

### 3.2 User Profile Manager

```python
import json
from pathlib import Path

class UserProfileManager:
    """Manage user profiles with persistence and CRUD."""

    def __init__(self, storage_path: str = "users/"):
        self.storage_path = Path(storage_path)
        self.storage_path.mkdir(parents=True, exist_ok=True)
        self._profiles: dict[str, UserProfile] = {}
        self._load_all()

    def get_profile(self, user_id: str) -> UserProfile:
        """Get or create a user profile."""
        if user_id not in self._profiles:
            self._profiles[user_id] = UserProfile(user_id=user_id)
            self._save_profile(user_id)
        return self._profiles[user_id]

    def update_preferences(
        self, user_id: str, preferences: dict
    ) -> UserProfile:
        """Update specific preferences for a user."""
        profile = self.get_profile(user_id)
        
        for key, value in preferences.items():
            if hasattr(profile.preferences, key):
                setattr(profile.preferences, key, value)
        
        profile.updated_at = datetime.now()
        self._save_profile(user_id)
        return profile

    def record_interaction(
        self,
        user_id: str,
        model_id: str,
        query: str,
        response: str,
        rating: Optional[float] = None,
        tokens_used: int = 0,
        domain: Optional[str] = None,
    ):
        """Record a user-model interaction for analytics."""
        profile = self.get_profile(user_id)
        
        # Add to usage history (keep last 100)
        profile.model_usage_history.append({
            "timestamp": datetime.now().isoformat(),
            "model_id": model_id,
            "query_length": len(query),
            "response_length": len(response),
            "rating": rating,
            "tokens_used": tokens_used,
            "domain": domain,
        })
        if len(profile.model_usage_history) > 100:
            profile.model_usage_history = profile.model_usage_history[-100:]

        # Update model ratings
        if rating is not None:
            if model_id not in profile.model_ratings:
                profile.model_ratings[model_id] = rating
            else:
                # Moving average
                prev = profile.model_ratings[model_id]
                profile.model_ratings[model_id] = prev * 0.7 + rating * 0.3

        profile.updated_at = datetime.now()
        self._save_profile(user_id)

    def get_preferred_model(self, user_id: str) -> Optional[str]:
        """Get the user's preferred model based on settings and history."""
        profile = self.get_profile(user_id)
        
        # Explicit preference takes priority
        if profile.preferences.preferred_model:
            return profile.preferences.preferred_model
        
        # If ratings exist, return highest-rated
        if profile.model_ratings:
            return max(profile.model_ratings, key=profile.model_ratings.get)
        
        return None

    def get_preference(
        self, user_id: str, key: str, default: Any = None
    ) -> Any:
        """Get a specific preference value."""
        profile = self.get_profile(user_id)
        return getattr(profile.preferences, key, default)

    def get_system_prompt_override(self, user_id: str) -> str:
        """Generate system prompt additions based on user preferences."""
        profile = self.get_profile(user_id)
        prefs = profile.preferences
        additions = []

        # Tone
        tone_map = {
            "professional": "Use professional, formal language.",
            "casual": "Use conversational, friendly language.",
            "technical": "Use precise technical language. Assume expert knowledge.",
            "concise": "Be concise. Prefer short responses with key information only.",
        }
        additions.append(tone_map.get(prefs.tone, tone_map["professional"]))

        # Detail level
        if prefs.detail_level == "brief":
            additions.append("Keep responses brief. Provide a summary first, then details on request.")
        elif prefs.detail_level == "thorough":
            additions.append("Provide thorough, detailed responses with full explanations.")
        elif prefs.detail_level == "balanced":
            additions.append("Balance detail with brevity. Cover key points thoroughly.")

        # Knowledge depth
        depth_map = {
            "beginner": "Explain concepts as if teaching a beginner. Define all technical terms.",
            "intermediate": "Assume working knowledge of core concepts. Explain advanced topics.",
            "expert": "Assume expert-level knowledge. Skip basic explanations.",
        }
        additions.append(depth_map.get(prefs.knowledge_depth, depth_map["intermediate"]))

        # Code style
        if prefs.code_style == "python_pep8":
            additions.append("Follow PEP 8 style for Python code.")

        # Examples
        if prefs.include_examples:
            additions.append("Include practical examples to illustrate concepts.")
        if prefs.cite_sources:
            additions.append("Cite sources for factual claims.")

        return "\n".join(additions)

    def _save_profile(self, user_id: str):
        """Persist a user profile to disk."""
        profile = self._profiles[user_id]
        filepath = self.storage_path / f"{user_id}.json"
        
        data = {
            "user_id": profile.user_id,
            "name": profile.name,
            "email": profile.email,
            "created_at": profile.created_at.isoformat(),
            "updated_at": profile.updated_at.isoformat(),
            "preferences": {
                "tone": profile.preferences.tone,
                "detail_level": profile.preferences.detail_level,
                "response_format": profile.preferences.response_format,
                "code_style": profile.preferences.code_style,
                "test_first": profile.preferences.test_first,
                "include_comments": profile.preferences.include_comments,
                "preferred_language": profile.preferences.preferred_language,
                "preferred_model": profile.preferences.preferred_model,
                "creativity": profile.preferences.creativity,
                "max_tokens_per_response": profile.preferences.max_tokens_per_response,
                "knowledge_depth": profile.preferences.knowledge_depth,
                "include_examples": profile.preferences.include_examples,
                "cite_sources": profile.preferences.cite_sources,
                "auto_execute_code": profile.preferences.auto_execute_code,
                "confirmation_for_writes": profile.preferences.confirmation_for_writes,
                "show_token_usage": profile.preferences.show_token_usage,
            },
            "active_domains": profile.active_domains,
            "domain_proficiencies": profile.domain_proficiencies,
            "model_usage_history": profile.model_usage_history[-100:],
            "model_ratings": profile.model_ratings,
            "custom_skills": profile.custom_skills,
            "favorite_skills": profile.favorite_skills,
            "skill_usage_count": profile.skill_usage_count,
            "opt_in_collaborative": profile.opt_in_collaborative,
            "collaboration_group": profile.collaboration_group,
            "enabled_features": profile.enabled_features,
        }
        
        filepath.write_text(json.dumps(data, ensure_ascii=False, indent=2))

    def _load_all(self):
        """Load all user profiles from disk."""
        for filepath in self.storage_path.glob("*.json"):
            try:
                data = json.loads(filepath.read_text())
                prefs = UserPreferences(**data.get("preferences", {}))
                profile = UserProfile(
                    user_id=data["user_id"],
                    name=data.get("name", ""),
                    email=data.get("email", ""),
                    created_at=datetime.fromisoformat(data["created_at"]),
                    updated_at=datetime.fromisoformat(data.get("updated_at", data["created_at"])),
                    preferences=prefs,
                    active_domains=data.get("active_domains", ["software_engineering"]),
                    domain_proficiencies=data.get("domain_proficiencies", {}),
                    model_usage_history=data.get("model_usage_history", []),
                    model_ratings=data.get("model_ratings", {}),
                    custom_skills=data.get("custom_skills", []),
                    favorite_skills=data.get("favorite_skills", []),
                    skill_usage_count=data.get("skill_usage_count", {}),
                    opt_in_collaborative=data.get("opt_in_collaborative", False),
                    collaboration_group=data.get("collaboration_group", ""),
                    enabled_features=data.get("enabled_features", ["agents", "tools", "workflows"]),
                )
                self._profiles[data["user_id"]] = profile
            except Exception as e:
                print(f"Failed to load user profile {filepath}: {e}")
```

### 3.3 Preference Learning Engine

```python
class PreferenceLearner:
    """Learn user preferences implicitly from behavior."""

    def __init__(self, profile_manager: UserProfileManager):
        self.profiles = profile_manager

    def learn_from_rating(
        self, user_id: str, model_id: str, rating: float
    ):
        """Learn from explicit user rating."""
        profile = self.profiles.get_profile(user_id)
        
        # Update model rating
        profile.model_ratings[model_id] = rating
        profile.updated_at = datetime.now()
        
        # If consistently rating high for specific model, prefer it
        if rating >= 4.0 and model_id not in profile.model_usage_history:
            # Boost this model
            pass

    def learn_from_correction(
        self,
        user_id: str,
        original: str,
        corrected: str,
        context: dict,
    ):
        """Learn from user corrections (user edits the model's output)."""
        profile = self.profiles.get_profile(user_id)
        
        # Analyze correction patterns
        original_len = len(original)
        corrected_len = len(corrected)
        
        # If user consistently shortens responses, they prefer conciseness
        if corrected_len < original_len * 0.7:
            # T slightly toward brief
            current_depth = profile.preferences.detail_level
            if current_depth == "thorough":
                profile.preferences.detail_level = "balanced"
        elif corrected_len > original_len * 1.3:
            # User adds more detail
            if current_depth == "brief":
                profile.preferences.detail_level = "balanced"
        
        # Check for tone corrections
        formal_markers = ["please", "would you", "could you", "thank you"]
        casual_markers = ["hey", "yeah", "cool", "got it"]
        
        has_formal = any(m in corrected.lower() for m in formal_markers)
        has_casual = any(m in corrected.lower() for m in casual_markers)
        
        if has_formal and not has_casual:
            profile.preferences.tone = "professional"
        elif has_casual and not has_formal:
            profile.preferences.tone = "casual"

    def learn_from_behavior(
        self,
        user_id: str,
        action: str,
        context: dict,
    ):
        """Learn from user behavior patterns."""
        profile = self.profiles.get_profile(user_id)
        
        # User runs code without asking → prefer auto-execute
        if action == "execute_code" and not context.get("asked"):
            profile.preferences.auto_execute_code = True
        
        # User always approves tool execution → reduce confirmation prompts
        if action == "approve_tool":
            current_approvals = context.get("approval_count", 0)
            if current_approvals > 10:
                profile.preferences.confirmation_for_writes = False
        
        # User frequently uses a specific skill → add to favorites
        if action == "use_skill":
            skill_id = context.get("skill_id")
            if skill_id:
                profile.skill_usage_count[skill_id] = profile.skill_usage_count.get(skill_id, 0) + 1
                if profile.skill_usage_count[skill_id] >= 5:
                    if skill_id not in profile.favorite_skills:
                        profile.favorite_skills.append(skill_id)

    def get_suggestions(
        self, user_id: str
    ) -> list[dict]:
        """Generate personalization suggestions based on learned patterns."""
        profile = self.profiles.get_profile(user_id)
        suggestions = []

        # Suggest model based on ratings
        if profile.model_ratings:
            best_model = max(profile.model_ratings, key=profile.model_ratings.get)
            suggestions.append({
                "type": "model_preference",
                "suggestion": f"Set {best_model} as your default model",
                "confidence": profile.model_ratings[best_model] / 5.0,
            })

        # Suggest favorite skills
        if profile.skill_usage_count:
            most_used = max(profile.skill_usage_count, key=profile.skill_usage_count.get)
            suggestions.append({
                "type": "favorite_skill",
                "suggestion": f"Add '{most_used}' to your favorites",
                "confidence": min(profile.skill_usage_count[most_used] / 10.0, 1.0),
            })

        return suggestions
```

### 3.4 Personal Skills

```python
class PersonalSkillManager:
    """Allow users to create and manage their own custom skills."""

    def __init__(self, skill_registry: SkillRegistry, profile_manager: UserProfileManager):
        self.skills = skill_registry
        self.profiles = profile_manager

    async def create_skill(
        self, user_id: str, name: str, description: str,
        prompt_template: str, tools: Optional[list[str]] = None,
    ) -> SkillDefinition:
        """Create a personal skill for a user."""
        skill_id = f"user_{user_id}_{name.lower().replace(' ', '_')}"
        
        skill = SkillDefinition(
            id=skill_id,
            name=name,
            version="1.0.0",
            description=description,
            skill_type=SkillType.AGENT,
            author=f"user:{user_id}",
            tags=["personal", f"user:{user_id}"],
            parameters=[
                SkillParameter(name="input", type="string", description="Input for the skill"),
            ],
            system_prompt_template=prompt_template,
            required_tools=tools or [],
            agent_type="reflective",
        )
        
        self.skills.register(skill)
        
        # Add to user's custom skills
        profile = self.profiles.get_profile(user_id)
        if skill_id not in profile.custom_skills:
            profile.custom_skills.append(skill_id)
        
        return skill

    async def fork_skill(
        self, user_id: str, source_skill_id: str,
        new_name: str, version: Optional[str] = None,
    ) -> SkillDefinition:
        """Fork an existing skill as a user's personal skill."""
        source = self.skills.get(source_skill_id, version)
        if not source:
            raise ValueError(f"Source skill '{source_skill_id}' not found")
        
        forked = SkillDefinition(
            id=f"user_{user_id}_{new_name.lower().replace(' ', '_')}",
            name=new_name,
            version="1.0.0",
            description=f"Forked from {source_skill_id}: {source.description}",
            skill_type=source.skill_type,
            author=f"user:{user_id}",
            tags=source.tags + ["forked", f"user:{user_id}"],
            parameters=source.parameters,
            tool_name=source.tool_name,
            tool_args_template=source.tool_args_template,
            system_prompt_template=source.system_prompt_template,
            required_tools=source.required_tools,
            agent_type=source.agent_type,
            model_preference=source.model_preference,
            sub_skills=source.sub_skills,
            examples=source.examples,
        )
        
        self.skills.register(forked)
        
        profile = self.profiles.get_profile(user_id)
        if forked.id not in profile.custom_skills:
            profile.custom_skills.append(forked.id)
        
        return forked
```

### 3.5 Personalized Agent

```python
class PersonalizedAgent(DomainAwareAgent):
    """Agent fully personalized to a user."""

    def __init__(
        self,
        *args,
        user_id: str = "",
        profile_manager: Optional[UserProfileManager] = None,
        preference_learner: Optional[PreferenceLearner] = None,
        personal_skills: Optional[PersonalSkillManager] = None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.user_id = user_id
        self.profiles = profile_manager or UserProfileManager()
        self.learner = preference_learner
        self.personal_skills = personal_skills
        self._user_profile: Optional[UserProfile] = None

    async def run(self, goal: str, **kwargs) -> AsyncIterator[AgentStep]:
        # 1. Load user profile
        self._user_profile = self.profiles.get_profile(self.user_id)
        
        # 2. Apply personal preferences to system prompt
        personal_prompt = self.profiles.get_system_prompt_override(self.user_id)
        if personal_prompt:
            self.system_prompt += f"\n\n=== User Preferences ===\n{personal_prompt}"
        
        # 3. Override model preference
        preferred = self.profiles.get_preferred_model(self.user_id)
        if preferred and not kwargs.get("model_id"):
            self.model_id = preferred
        
        # 4. Load personal skills
        for skill_id in self._user_profile.custom_skills:
            try:
                await self.load_skill(skill_id)
            except ValueError:
                pass  # Skill might be deleted
        
        # 5. Run with personalization
        yield AgentStep(
            step_number=0,
            thought=f"Personalized for {self._user_profile.name or self.user_id}",
            status=AgentStatus.THINKING,
        )
        
        async for step in super().run(goal, **kwargs):
            yield step
        
        # 6. Record interaction (post-run)
        if step and step.status in ("completed", "failed"):
            self.profiles.record_interaction(
                user_id=self.user_id,
                model_id=self.model_id or "unknown",
                query=goal,
                response=step.output or "",
                tokens_used=0,  # Would be tracked from harness
                domain=self.current_domain.id if self.current_domain else None,
            )

    async def record_feedback(self, rating: float):
        """Record explicit user feedback on the last response."""
        if self.learner and self.user_id:
            self.learner.learn_from_rating(
                self.user_id, self.model_id or "unknown", rating
            )

    async def record_correction(self, original: str, corrected: str):
        """Record a user correction."""
        if self.learner and self.user_id:
            self.learner.learn_from_correction(
                self.user_id, original, corrected, {}
            )
```

### 3.6 Usage Analytics

```python
class UsageAnalytics:
    """Aggregate usage analytics across users."""

    def __init__(self, profile_manager: UserProfileManager):
        self.profiles = profile_manager

    def get_user_stats(self, user_id: str) -> dict:
        """Get usage statistics for a specific user."""
        profile = self.profiles.get_profile(user_id)
        history = profile.model_usage_history
        
        if not history:
            return {"total_interactions": 0}
        
        total_tokens = sum(h.get("tokens_used", 0) for h in history)
        avg_rating = sum(h["rating"] for h in history if h.get("rating")) / max(
            sum(1 for h in history if h.get("rating")), 1
        )
        
        # Model distribution
        model_usage = {}
        for h in history:
            model_id = h.get("model_id", "unknown")
            model_usage[model_id] = model_usage.get(model_id, 0) + 1
        
        return {
            "user_id": user_id,
            "total_interactions": len(history),
            "total_tokens_used": total_tokens,
            "average_rating": round(avg_rating, 2),
            "model_distribution": model_usage,
            "top_domains": self._top_n(
                [h.get("domain") for h in history if h.get("domain")], 3
            ),
            "preferred_tone": profile.preferences.tone,
            "preferred_detail": profile.preferences.detail_level,
        }

    def get_global_stats(self) -> dict:
        """Get aggregate statistics across all users."""
        all_users = list(self.profiles._profiles.values())
        
        if not all_users:
            return {"total_users": 0}
        
        total_interactions = sum(
            len(p.model_usage_history) for p in all_users
        )
        total_tokens = sum(
            sum(h.get("tokens_used", 0) for h in p.model_usage_history)
            for p in all_users
        )
        
        # Aggregate model ratings
        all_ratings = {}
        for p in all_users:
            for model_id, rating in p.model_ratings.items():
                if model_id not in all_ratings:
                    all_ratings[model_id] = []
                all_ratings[model_id].append(rating)
        
        avg_model_ratings = {
            model_id: round(sum(ratings) / len(ratings), 2)
            for model_id, ratings in all_ratings.items()
        }
        
        return {
            "total_users": len(all_users),
            "total_interactions": total_interactions,
            "total_tokens_used": total_tokens,
            "average_model_ratings": avg_model_ratings,
            "tone_preferences": self._count_by(
                all_users, lambda p: p.preferences.tone
            ),
            "detail_preferences": self._count_by(
                all_users, lambda p: p.preferences.detail_level
            ),
            "active_domains": self._count_by(
                all_users, lambda p: p.active_domains[0] if p.active_domains else "none"
            ),
        }

    def _top_n(self, items: list, n: int) -> list[tuple]:
        from collections import Counter
        return Counter(items).most_common(n)

    def _count_by(self, profiles: list, key_fn) -> dict:
        counts = {}
        for p in profiles:
            k = key_fn(p)
            counts[k] = counts.get(k, 0) + 1
        return counts
```

---

## 4. API Endpoints

```python
# === User Profile API ===

@app.route("/api/user/<user_id>/profile", methods=["GET"])
async def get_user_profile(user_id: str):
    profile = profile_manager.get_profile(user_id)
    return jsonify({
        "user_id": profile.user_id,
        "name": profile.name,
        "preferences": profile.preferences.__dict__,
        "custom_skills": profile.custom_skills,
        "favorite_skills": profile.favorite_skills,
    })

@app.route("/api/user/<user_id>/preferences", methods=["PATCH"])
async def update_preferences(user_id: str):
    data = request.json
    profile = profile_manager.update_preferences(user_id, data)
    return jsonify({"success": True, "preferences": profile.preferences.__dict__})

@app.route("/api/user/<user_id>/feedback", methods=["POST"])
async def submit_feedback(user_id: str):
    data = request.json
    profile_manager.record_interaction(
        user_id=user_id,
        model_id=data.get("model_id", "unknown"),
        query=data.get("query", ""),
        response=data.get("response", ""),
        rating=data.get("rating"),
        tokens_used=data.get("tokens_used", 0),
        domain=data.get("domain"),
    )
    return jsonify({"success": True})

@app.route("/api/user/<user_id>/skills", methods=["POST"])
async def create_personal_skill(user_id: str):
    data = request.json
    skill = await personal_skills.create_skill(
        user_id=user_id,
        name=data["name"],
        description=data.get("description", ""),
        prompt_template=data["prompt_template"],
        tools=data.get("tools"),
    )
    return jsonify({"skill_id": skill.id, "version": skill.version}), 201

@app.route("/api/user/<user_id>/analytics", methods=["GET"])
async def user_analytics(user_id: str):
    stats = analytics.get_user_stats(user_id)
    return jsonify(stats)

@app.route("/api/admin/analytics/global", methods=["GET"])
async def global_analytics():
    stats = analytics.get_global_stats()
    return jsonify(stats)
```

---

## 5. Implementation Plan

### Sprint 1: User Profile System (Weeks 1–2)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `UserPreferences` + `UserProfile` dataclasses | Dev | 3 | Data models |
| `UserProfileManager` with JSON persistence | Dev | 6 | Profile CRUD |
| Preference API endpoints | Dev | 4 | REST API |
| Profile admin UI (basic) | Dev | 6 | Profile viewer |
| Unit tests for profile operations | Dev | 4 | Test suite |

### Sprint 2: Preference Learning (Weeks 3–4)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `PreferenceLearner` (explicit ratings) | Dev | 4 | Rating learning |
| Correction pattern analysis | Dev | 6 | Implicit learning |
| Behavior tracking (execute, approve, skill use) | Dev | 5 | Behavior learner |
| System prompt generation from preferences | TL | 5 | Prompt builder |
| `PersonalizedAgent` integration | Dev | 6 | Phase 3/7 integration |
| Preference learning tests | Dev | 5 | Test suite |

### Sprint 3: Personal Skills + Analytics (Weeks 5–6)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `PersonalSkillManager` (create/fork) | Dev | 6 | Skill creation |
| Personal skill API endpoints | Dev | 4 | REST API |
| `UsageAnalytics` (per-user + global) | Dev | 6 | Analytics engine |
| Analytics dashboards (admin) | Dev | 6 | Dashboard |
| Collaborative filtering stubs | TL | 4 | Opt-in grouping |
| E2E: personalized agent flow | Dev | 6 | Integration tests |

### Sprint 4: Feedback Loop (Weeks 7–8)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| User-facing feedback UI (ratings) | Dev | 6 | Rating widget |
| "Did this help?" interaction loop | Dev | 4 | UX feedback |
| Preference suggestions API | Dev | 3 | Suggestions |
| Preference reset/rollback | Dev | 3 | Versioned preferences |
| A/B test framework (personalized vs generic) | TL | 6 | Experimentation |
| Privacy controls + data export | Dev | 5 | GDPR compliance |
| Documentation + user guide | TL | 6 | User docs |

---

## 6. Privacy & Ethics

### 6.1 Data Governance

| Principle | Implementation |
|-----------|---------------|
| Data minimization | Only store preferences and interactions; no PII beyond user_id |
| Right to deletion | `DELETE /api/user/{id}` removes all profile data |
| Data portability | `GET /api/user/{id}/export` returns all data as JSON |
| Opt-in collaboration | Collaborative filtering is opt-in, default off |
| Anonymized analytics | Global stats never expose individual user data |
| Retention policy | Interaction history auto-pruned after 90 days |

### 6.2 User Control

```python
class PrivacyManager:
    """Manage user privacy controls."""

    def __init__(self, profile_manager: UserProfileManager):
        self.profiles = profile_manager

    async def delete_user(self, user_id: str) -> bool:
        """Permanently delete a user and all associated data."""
        if user_id in self.profiles._profiles:
            del self.profiles._profiles[user_id]
        
        # Delete profile file
        filepath = self.profiles.storage_path / f"{user_id}.json"
        if filepath.exists():
            filepath.unlink()
        
        # Delete user memory (delegate to Phase 4)
        # await memory_manager.clear(user_id=user_id)
        
        return True

    async def export_user_data(self, user_id: str) -> dict:
        """Export all user data in portable format."""
        profile = self.profiles.get_profile(user_id)
        return {
            "exported_at": datetime.now().isoformat(),
            "profile": {
                "preferences": profile.preferences.__dict__,
                "custom_skills": profile.custom_skills,
                "model_ratings": profile.model_ratings,
            },
            "interaction_history": profile.model_usage_history,
        }

    def get_privacy_settings(self, user_id: str) -> dict:
        """Get current privacy settings."""
        profile = self.profiles.get_profile(user_id)
        return {
            "opt_in_collaborative": profile.opt_in_collaborative,
            "collaboration_group": profile.collaboration_group,
            "data_retention_days": 90,
            "analytics_opt_out": False,
        }
```

---

## 7. Risks & Mitigations

| Risk | Probability | Impact | Mitigation |
|------|-----------|--------|------------|
| User data leak across accounts | Low | Critical | Strict user_id isolation; encryption at rest; audit logging |
| Preference learning reinforces bad patterns | Medium | Medium | Periodically reset to defaults; user can clear learning |
| Privacy regulations (GDPR, CCPA) | Medium | High | Privacy-first design; data export/delete API; retention limits |
| Users feel "watched" by personalization | Medium | Low | Transparent UI showing learned preferences; manual override |
| Personal skill namespace conflicts | Low | Low | Prefix with user_id; user-scoped visibility |
| Cold start (new user, no data) | High | Low | Use generic defaults until sufficient data collected (5+ interactions) |

---

## 8. Series Conclusion

### 8.1 Complete Phase Map

| Phase | Name | Depends On | Effort | Key Deliverable |
|-------|------|-----------|--------|-----------------|
| 0 | Foundation | — | 6–8w | Provider adapters, harness core |
| 1 | Provider Mesh | Phase 0 | 4–6w | Intelligent routing, fallback, cost mgmt |
| 2 | Tool System | Phase 0 | 6w | Tool registry, schema gen, sandbox |
| 3 | Agent Framework | Phase 2 | 6–8w | ReAct/Planner/Reflective agents |
| 4 | Memory Systems | Phase 3 | 6–8w | STM/MTM/LTM, embeddings, RAG |
| 5 | Workflow Engine | Phase 3,4 | 6–8w | DAG pipelines, scheduler, HITL |
| 6 | Skills Library | Phase 4,2 | 6w | Skill catalog, composition, registry |
| 7 | Domain Adaptation | Phase 4,6 | 6–8w | RAG, domain detection, KB |
| 8 | User Personalization | Phase 4,6,7 | 6–8w | Profiles, preference learning, analytics |

**Total estimated effort**: 52–68 weeks (12–16 months)  
**Recommended pacing**: Phase 0→1→2→3→4 as critical path; 5,6,7,8 can partially parallelize

### 8.2 Model Capability Mapping

| Component | Best Model | Rationale |
|-----------|-----------|-----------|
| Schema generation (Phase 2) | DeepSeek V4 Pro | Structured output support |
| Agent creativity (Phase 3) | Kimi k2.7 Code | High temperature, creative tasks |
| Agent creativity (Phase 3) | Kimi k2.7 Code | High temperature, creative tasks |
| Memory summarization (Phase 4) | GLM 5.2 | Long context, good compression |
| RAG retrieval (Phase 7) | GLM 5.2 | Multimodal understanding |
| User profiling (Phase 8) | GLM 5.2 | Pattern recognition |
| Natural conversation | Kimi k2.7 Code | Creative, engaging responses || Natural conversation | Kimi k2.7 Code | Creative, engaging responses |

### 8.3 Architectural Principles (Recap)

1. **Layered isolation**: Each phase builds on lower phases without breaking them
2. **Open-closed**: Core interfaces are stable; extensions add without modification
3. **Pluggable providers**: Every adapter, embedder, and store can be swapped
4. **Observability-first**: Every decision is logged, every cost is tracked
5. **Privacy by design**: User data is isolated, portable, and deletable
## 9. Acceptance Criteria

### User Profile CRUD
- [ ] **AC-8.1**: `UserProfileManager.create_profile(user_id)` → profile persisted to `storage_path/{user_id}.json`; `get_profile(user_id)` returns identical data
- [ ] **AC-8.2**: `update_preferences(user_id, {"verbosity": "detailed", "language": "fr"})` → only specified fields updated; other preferences unchanged
- [ ] **AC-8.3**: `delete_user(user_id)` → profile file deleted, all memory items for that user removed (Phase 4 `clear(user_id=user_id)`), analytics data purged
- [ ] **AC-8.4**: `export_user_data(user_id)` → valid JSON with all profile data + interaction history; re-importable to same or different instance
- [ ] **AC-8.5**: Two users with different `user_id` → completely isolated profiles; no cross-user data leakage in any API call

### Preference Learning
- [ ] **AC-8.6**: User rates 5 "concise" responses positively and 3 "detailed" responses negatively → after 8 interactions, `preferred_styles` includes `concise` with weight > 0.5 and `detailed` with weight ≤ 0.3
- [ ] **AC-8.7**: User corrects "Use async/await" → "Use synchronous" 3 times → `PreferenceLearner` detects correction pattern; future code replies favor synchronous
- [ ] **AC-8.8**: `generate_system_prompt(user_id)` produces a prompt blending all learned preferences: verbosity, language, style, technical level, code conventions
- [ ] **AC-8.9**: Cold start (0 interactions) → `generate_system_prompt(user_id)` returns generic defaults; no errors, no empty prompt
- [ ] **AC-8.10**: `reset_preferences(user_id)` clears all learned preferences to defaults; profile structure preserved

### Personal Skills
- [ ] **AC-8.11**: User creates `personal_skill(name="my-deploy-script", prompt_template="...")` → skill saved with `owner=user_id`; only visible to that user
- [ ] **AC-8.12**: User forks built-in skill `code_review` → personal copy created with `forked_from="code_review@1.0.0"`; user edits independent of original
- [ ] **AC-8.13**: `PersonalSkillManager.list(user_id)` returns user's personal skills + built-in skills; personal skills prioritized in search
- [ ] **AC-8.14**: Personal skill marked `is_public=True` → appears in global catalog; other users can fork it

### Analytics
- [ ] **AC-8.15**: `get_user_stats(user_id)` returns: total interactions, tokens used, favorite model, most used skill, average rating, active days
- [ ] **AC-8.16**: `get_global_stats()` returns aggregate data (total users, total tokens, top models) — no individual user data exposed
- [ ] **AC-8.17**: Interaction record with `rating=4` → `UsageAnalytics` updates rolling average for that model and that skill

### Privacy & Compliance
- [ ] **AC-8.18**: `PrivacyManager.delete_user(user_id)` → all traces removed within 30s; confirmation returned; subsequent requests for `user_id` return 404
- [ ] **AC-8.19**: `GET /api/user/{id}/export` → returns all user data in machine-readable JSON; includes metadata (exported_at timestamp)
- [ ] **AC-8.20**: Interaction history older than 90 days → auto-purged by retention job; data no longer accessible
- [ ] **AC-8.21**: `opt_in_collaborative = False` (default) → user data never included in collaborative filtering; preference learning uses only explicit feedback

### Feedback Loop
- [ ] **AC-8.22**: "Did this help?" rating submitted → `record_interaction()` called; preference weights updated within same request-response cycle
- [ ] **AC-8.23**: `suggest_preferences(user_id)` returns 2-5 actionable suggestions ("You seem to prefer concise answers. Would you like to make this default?") based on observed behavior patterns
- [ ] **AC-8.24**: A/B test: `PersonalizedAgent` vs generic agent → user satisfaction scores trackable per variant; analytics dashboard shows comparison

### Integration Handoff
- [ ] **AC-8.25**: Phase 3 Agent with `preferences=user_profile.preferences` → system prompt auto-includes user's style and technical level
- [ ] **AC-8.26**: Phase 6 Skill search prioritizes user's `favorite_skills` → favorites appear first in results
- [ ] **AC-8.27**: Phase 7 DomainAdapter reads `user_profile.preferred_domains` → boosts those domain prompts when confidence is borderline

---

6. **Fail gracefully**: Every component has a fallback chain
7. **Configuration over code**: Behavior is controlled by YAML, not Python changes

---

*End of Phase 8 PRD. End of Model-Harness PRD Series.*
