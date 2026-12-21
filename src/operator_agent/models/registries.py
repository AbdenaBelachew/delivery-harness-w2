"""Pydantic schemas for the three registries. extra='forbid' everywhere: an unknown field makes an entry invalid and it is never loaded."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------- owner ----------------
class ContactLimits(Strict):
    max_messages_per_prospect_per_week: int = Field(ge=0)
    min_hours_between_messages: float = Field(ge=0)
    max_total_messages_per_day: int = Field(ge=0)


class Budget(Strict):
    daily_model_usd: float = Field(ge=0)
    per_run_model_usd: float = Field(ge=0)
    max_model_calls_per_run: int = Field(ge=1)
    max_pilot_orders: int = Field(ge=0)


class PricingPermissions(Strict):
    agents_may_quote_approved_prices: bool = True
    max_discount_pct_without_approval: float = Field(default=0, ge=0, le=100)


class Goal(Strict):
    goal: str
    target: int = Field(ge=0)
    period_days: int = Field(ge=1)


class OwnerConfig(Strict):
    owner_id: str
    identity: str
    business_name: str
    communication_preferences: dict[str, str] = {}
    goals: list[Goal] = Field(min_length=1)
    budget: Budget
    approval_permissions: dict[str, bool]          # action_type -> owner may be asked
    pricing_permissions: PricingPermissions
    contact_limits: ContactLimits
    business_rules: list[str] = []
    approved_templates: list[str] = []
    approval_ttl_hours: float = Field(default=48, gt=0)


# ---------------- product ----------------
class Capability(Strict):
    capability_id: str
    statement: str
    evidence: list[str] = Field(min_length=1, description="repo-relative file paths or test ids that back the statement")


class PriceItem(Strict):
    price_id: str
    description: str
    amount_cents: int = Field(ge=0)
    currency: str = "USD"


class ProductEntry(Strict):
    product_id: str
    name: str
    version: str
    status: Literal["active", "draft", "retired"]
    owner_id: str
    description: str
    target_customers: list[str]
    capabilities: list[Capability]
    supported_technologies: list[str]
    known_limitations: list[str] = Field(min_length=1)
    unsupported_capabilities: list[str] = []
    pricing_model: str
    approved_prices: list[PriceItem]
    max_discount_pct: float = Field(default=0, ge=0, le=100)
    pilot_terms: dict[str, str]
    delivery_channel: Literal["factory_contract_v1", "simulated_internal"]
    capacity: int = Field(ge=0)
    lead_time_days: int = Field(ge=0)
    common_objections: dict[str, str] = {}
    config_history: list[str] = []

    @model_validator(mode="after")
    def _unique(self):
        ids = [c.capability_id for c in self.capabilities]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate capability_id")
        return self


# ---------------- agent ----------------
Tier = Literal["ACT", "ACT_AND_NOTIFY", "APPROVAL_REQUIRED"]  # NEVER is never grantable to an agent


class AgentEntry(Strict):
    agent_id: str
    name: str
    version: int = Field(ge=1)
    base_agent: str = "shared_executor"
    role: Literal["lead", "specialist"]
    objective: str
    instructions: str
    model: str
    model_config_params: dict[str, float | int | str] = {}
    token_budget: int = Field(gt=0)
    daily_cost_limit_usd: float = Field(ge=0)
    max_turns: int = Field(ge=1, le=20)
    tools: list[str]
    tool_permissions: dict[str, Tier]
    policy_tiers: list[Tier]
    context_recipe: str
    memory_scopes: dict[str, list[Literal["read", "write"]]]   # scope -> permissions
    triggers: list[str]
    skills: list[str] = []
    evaluation_requirements: list[str] = []
    enabled: bool = True
    lineage: str | None = None
    version_history: list[str] = []

    @model_validator(mode="after")
    def _tools_consistent(self):
        extra = set(self.tool_permissions) - set(self.tools)
        if extra:
            raise ValueError(f"tool_permissions for tools not in tools: {sorted(extra)}")
        missing = set(self.tools) - set(self.tool_permissions)
        if missing:
            raise ValueError(f"tools without a permission tier: {sorted(missing)}")
        return self
