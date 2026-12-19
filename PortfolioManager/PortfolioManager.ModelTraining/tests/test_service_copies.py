"""The math service carries copies of two pieces of this code; they must stay identical, or the service no longer
forecasts the way the model was tested (see PortfolioManager.MathModule/app/forecast)."""
import ast
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
SERVICE = HERE.parent / "PortfolioManager.MathModule" / "app" / "forecast"


def after_docstring(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    body = ast.parse(text).body
    first_line = body[1].lineno if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) else 1
    return "\n".join(text.splitlines()[first_line - 1 :])


def function_source(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    node = next(n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.get_source_segment(text, node)


def test_features_are_the_same_code():
    assert after_docstring(SERVICE / "features.py") == after_docstring(HERE / "risk_model" / "features.py")


def test_garch_is_the_same_code():
    assert function_source(SERVICE / "garch.py", "garch_vol") == function_source(HERE / "risk_model" / "baselines.py", "garch_vol")
