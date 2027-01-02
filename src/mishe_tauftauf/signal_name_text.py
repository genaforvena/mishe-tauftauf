"""Signal identifier convention: `budget` and `budget-*` are the budget duties."""


def is_budget_signal(name: str) -> bool:
    return name == "budget" or name.startswith("budget-")
