"""Stand-ins for the model, the tools, the retriever and Stripe's API."""

from copilot.agent.schemas import Citation, Design, Plan, PlanOutline, Rewrite, StripeObject
from copilot.agent.tools import ToolResult
from copilot.llm import ModelCall, ModelError
from copilot.retrieval import SearchResult

DOCS = "https://docs.stripe.com/"


class FakeModel:
    """Returns scripted answers per node, in order, and records what it was sent."""

    def __init__(self, **script) -> None:
        self.script = {node: list(answers) for node, answers in script.items()}
        self.requests: list[dict] = []

    async def parse(self, *, node, instructions, content, schema):
        self.requests.append({"node": node, "instructions": instructions, "content": content})
        answers = self.script.get(node)
        if not answers:
            raise ModelError(f"{node}: no scripted answer")
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        assert isinstance(answer, schema), f"{node} expected {schema.__name__}"
        call = ModelCall(node, "fake-model", 100, 0, 600, 20, 0.001, 5)
        return answer, call


class FakeRetriever:
    name = "fake-retriever"

    def __init__(self, results_by_query: dict | None = None) -> None:
        self.queries: list[str] = []
        self.results_by_query = results_by_query

    async def search(self, query, k=5):
        self.queries.append(query)
        if self.results_by_query is not None:
            return self.results_by_query.get(query, [])[:k]
        return [chunk(1, "payment-links/create", "Create a payment link"),
                chunk(2, "billing/subscriptions/overview", "How subscriptions work")][:k]  # fmt: skip


def chunk(chunk_id: int, page: str, text: str) -> SearchResult:
    url = f"{DOCS}{page}.md"
    return SearchResult(chunk_id, url, url, page, text, 0.9)


def spec(type_: str, required: bool = False, **extra) -> dict:
    return {"type": type_, "description": "d" * 400, "required": required, **extra}


DETAILS = {
    "PostProducts": {
        "id": "PostProducts",
        "method": "POST",
        "path": "/v1/products",
        "summary": "Create a product",
        "llm_context": "Before calling this, ask the user about tax.",
        "parameters": {
            "path": {},
            "query": {},
            "body": {
                "name": spec("string", True),
                "description": spec("string"),
                "metadata": spec("object"),
                **{f"unused_{n}": spec("string") for n in range(30)},
            },
        },
    },
    "PostPrices": {
        "id": "PostPrices",
        "method": "POST",
        "path": "/v1/prices",
        "summary": "Create a price",
        "parameters": {
            "path": {},
            "query": {},
            "body": {
                "currency": spec("string", True),
                "product": spec("string"),
                "unit_amount": spec("integer"),
                "recurring": spec(
                    "object",
                    properties={
                        "interval": spec("string", True, enum=["day", "week", "month", "year"]),
                        "deep": spec("object", properties={"a": spec("object", properties={
                            "b": spec("object", properties={"c": spec("string")})})}),
                    },
                ),
            },
        },
    },
    "PostPaymentLinks": {
        "id": "PostPaymentLinks",
        "method": "POST",
        "path": "/v1/payment_links",
        "summary": "Create a payment link",
        "parameters": {
            "path": {},
            "query": {},
            "body": {
                "line_items": spec(
                    "array",
                    True,
                    items={"type": "object", "properties": {
                        "price": spec("string", True), "quantity": spec("integer", True)}},
                )
            },
        },
    },
}  # fmt: skip
SEARCH = {
    "product": [
        {"id": "PostProducts", "method": "POST", "path": "/v1/products", "summary": "Create"},
        {"id": "PostProductsId", "method": "POST", "path": "/v1/products/{id}", "summary": "Upd"},
        {"id": "DeleteProductsId", "method": "DELETE", "path": "/v1/products/{id}", "summary": "D"},
    ],
    "price": [{"id": "PostPrices", "method": "POST", "path": "/v1/prices", "summary": "Create"}],
    "payment link": [
        {"id": "PostPaymentLinks", "method": "POST", "path": "/v1/payment_links", "summary": "C"}
    ],
}
CREATED = {
    "PostProducts": {"id": "prod_1", "object": "product"},
    "PostPrices": {"id": "price_1", "object": "price"},
    "PostPaymentLinks": {"id": "plink_1", "object": "payment_link", "url": "https://buy.test/x"},
}


class FakeTools:
    """Plays the gateway: operation search, details, and writes that succeed or not."""

    def __init__(self, write_results: list[ToolResult] | None = None) -> None:
        self.calls: list[dict] = []
        self.write_results = write_results

    def named(self, name: str) -> list[dict]:
        return [call for call in self.calls if call["name"] == name]

    async def call(self, name, arguments, *, idempotency_key=None):
        self.calls.append({"name": name, "arguments": arguments, "key": idempotency_key})
        if name == "stripe_api_search":
            return ToolResult(False, "", {"data": SEARCH.get(arguments["resource"], [])})
        if name == "stripe_api_details":
            details = DETAILS.get(arguments["stripe_api_operation_id"])
            return ToolResult(details is None, "", details)
        if name == "stripe_api_write":
            if self.write_results is not None:
                return self.write_results.pop(0)
            return ToolResult(False, "", CREATED[arguments["stripe_api_operation_id"]])
        if name == "search_stripe_documentation":
            return ToolResult(False, "", {"results": [
                {"title": "Create a payment link", "url": f"{DOCS}payment-links/create",
                 "content": "Use the Dashboard or the API.", "type": "docs"},
                {"title": "No url", "content": "skipped", "type": "docs"},
            ]})  # fmt: skip
        return ToolResult(True, f"Denied by policy: no rule for tool {name!r}.")


class FakeStripe:
    def __init__(self, objects: dict[str, dict]) -> None:
        self.objects = objects
        self.paths: list[str] = []

    def get(self, path):
        self.paths.append(path)
        found = self.objects.get(path)
        return (200, found) if found else (404, {"error": {"message": "No such object"}})


def design(*source_ids: str, creates=("product", "price", "payment link")) -> Design:
    return Design(
        summary="Monthly subscription sold through a payment link.",
        products=["Payment Links", "Billing"],
        objects=[
            *[StripeObject(type=t, action="create", purpose="p", key_settings=[]) for t in creates],
            StripeObject(type="subscription", action="later", purpose="p", key_settings=[]),
        ],
        payment_flow=["Customer opens the link", "Stripe creates a subscription"],
        webhooks=[],
        risks=["Tax is not configured"],
        citations=[Citation(source_id=s, supports="payment links") for s in source_ids],
    )


OUTLINE = PlanOutline.model_validate(
    {
        "steps": [
            {"id": "step_1", "operation_id": "PostProducts", "purpose": "product",
             "parameter_names": ["name", "description"]},
            {"id": "step_2", "operation_id": "PostPrices", "purpose": "price",
             "parameter_names": ["currency", "product", "unit_amount", "recurring"]},
            {"id": "step_3", "operation_id": "PostPaymentLinks", "purpose": "link",
             "parameter_names": ["line_items"]},
        ]
    }
)  # fmt: skip


def plan(*steps: tuple[str, str]) -> Plan:
    return Plan.model_validate(
        {
            "steps": [
                {"id": f"step_{n}", "operation_id": op, "purpose": "p", "parameters_json": params}
                for n, (op, params) in enumerate(steps, start=1)
            ],
            "assumptions": ["The price is 15.00 USD; the scenario gave none."],
        }
    )


GOOD_PLAN = plan(
    ("PostProducts", '{"name": "Tea club", "description": "Monthly tea"}'),
    ("PostPrices", ('{"currency": "usd", "product": "$step_1.id", "unit_amount": 1500, '
                    '"recurring": {"interval": "month"}}')),
    ("PostPaymentLinks", '{"line_items": [{"price": "$step_2.id", "quantity": 1}]}'),
)  # fmt: skip


def script(**overrides) -> dict:
    base = {
        "rewrite": [Rewrite(queries=["payment link subscription", "recurring price"])],
        "design": [design("S1", "S2")],
        "plan_outline": [OUTLINE],
        "plan": [GOOD_PLAN],
    }
    return base | overrides
