"""What the model is asked to return at each step."""

from typing import Literal

from pydantic import BaseModel, Field


class Rewrite(BaseModel):
    queries: list[str] = Field(
        description="One to three short search queries in Stripe's own terms, one per topic."
    )


class StripeObject(BaseModel):
    type: str = Field(description="Singular Stripe object name, for example 'product'.")
    action: Literal["create", "later"] = Field(
        description="'create' for every object the scenario explicitly asks to create or set up "
        "now in the sandbox (including a specifically requested checkout session, draft invoice, "
        "customer, webhook endpoint, or billing portal configuration); 'later' for objects only "
        "created later when future buyers pay. Do not mark unrequested objects as 'create'."
    )
    purpose: str
    key_settings: list[str]


class Webhook(BaseModel):
    event: str
    reason: str


class Citation(BaseModel):
    source_id: str = Field(description="Id of a provided source, such as S2.")
    supports: str = Field(description="The part of the design this source supports.")


class Design(BaseModel):
    summary: str
    products: list[str] = Field(description="Stripe products used, for example Payment Links.")
    objects: list[StripeObject]
    payment_flow: list[str] = Field(description="What happens, step by step, when a buyer pays.")
    webhooks: list[Webhook]
    risks: list[str] = Field(description="Risks, limits and open questions.")
    citations: list[Citation]


class OutlineStep(BaseModel):
    id: str = Field(description="step_1, step_2, ... in the order they must run.")
    operation_id: str = Field(description="One of the operation ids offered, unchanged.")
    purpose: str
    parameter_names: list[str] = Field(
        description="Top-level parameters this step will set, from the operation's list."
    )


class PlanOutline(BaseModel):
    steps: list[OutlineStep]


class PlanStep(BaseModel):
    id: str
    operation_id: str
    purpose: str
    parameters_json: str = Field(
        description="A JSON object with the parameters for this call. To use the id of an "
        'object created by an earlier step, write the string "$step_1.id".'
    )


class Plan(BaseModel):
    steps: list[PlanStep]
    assumptions: list[str] = Field(
        description="Every value you chose because the scenario did not give it, such as a "
        "product name or an amount. Empty if there are none."
    )


class StepParameters(BaseModel):
    parameters_json: str
