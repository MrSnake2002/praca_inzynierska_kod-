# tylko liczby, pola, arytmetyka, porównania, if-else i FUNCTIONS; bez atrybutów i importów
import ast
import math
import operator

FUNCTIONS = {
    "abs": abs, "min": min, "max": max, "round": round,
    "int": int, "float": float, "bool": bool, "str": str,
    "sqrt": math.sqrt, "exp": math.exp, "log": math.log, "log10": math.log10, "pow": pow,
}
CONSTANTS = {"true": True, "false": False, "null": None, "True": True, "False": False, "None": None,
             "pi": math.pi, "e": math.e}

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
        ast.Pow: operator.pow}
_UNARY = {ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Not: operator.not_}
_CMP = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le,
        ast.Gt: operator.gt, ast.GtE: operator.ge, ast.In: lambda a, b: a in b,
        ast.NotIn: lambda a, b: a not in b}


class ExprError(ValueError):
    pass


class MissingVariable(ExprError):
    pass


class Expr:
    def __init__(self, text: str):
        self.text = str(text)
        try:
            self._tree = ast.parse(self.text, mode="eval").body
        except SyntaxError as e:
            raise ExprError(f"błąd składni w wyrażeniu {self.text!r}: {e.msg}") from None
        self.names: set[str] = set()
        self._check(self._tree)

    def _check(self, node) -> None:
        if isinstance(node, ast.Constant):
            return
        if isinstance(node, ast.Name):
            if node.id not in CONSTANTS:
                self.names.add(node.id)
            return
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS or node.keywords:
                raise ExprError(f"niedozwolona funkcja w {self.text!r} "
                                f"(dozwolone: {', '.join(sorted(FUNCTIONS))})")
            for arg in node.args:
                self._check(arg)
            return
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
            self._check(node.left)
            self._check(node.right)
        elif isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            self._check(node.operand)
        elif isinstance(node, ast.BoolOp):
            for v in node.values:
                self._check(v)
        elif isinstance(node, ast.Compare) and all(type(op) in _CMP for op in node.ops):
            self._check(node.left)
            for c in node.comparators:
                self._check(c)
        elif isinstance(node, ast.IfExp):
            self._check(node.test)
            self._check(node.body)
            self._check(node.orelse)
        elif isinstance(node, (ast.Tuple, ast.List)):
            for el in node.elts:
                self._check(el)
        else:
            raise ExprError(f"niedozwolona konstrukcja w {self.text!r}: {type(node).__name__}")

    def __call__(self, variables: dict):
        return self._eval(self._tree, variables)

    def _eval(self, node, v: dict):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in v:
                return v[node.id]
            if node.id in CONSTANTS:
                return CONSTANTS[node.id]
            raise MissingVariable(node.id)
        if isinstance(node, ast.Call):
            return FUNCTIONS[node.func.id](*(self._eval(a, v) for a in node.args))
        if isinstance(node, ast.BinOp):
            return _BIN[type(node.op)](self._eval(node.left, v), self._eval(node.right, v))
        if isinstance(node, ast.UnaryOp):
            return _UNARY[type(node.op)](self._eval(node.operand, v))
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                result = True
                for val in node.values:
                    result = self._eval(val, v)
                    if not result:
                        return result
                return result
            result = False
            for val in node.values:
                result = self._eval(val, v)
                if result:
                    return result
            return result
        if isinstance(node, ast.Compare):
            left = self._eval(node.left, v)
            for op, comp in zip(node.ops, node.comparators):
                right = self._eval(comp, v)
                if not _CMP[type(op)](left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return self._eval(node.body if self._eval(node.test, v) else node.orelse, v)
        if isinstance(node, ast.Tuple):
            return tuple(self._eval(el, v) for el in node.elts)
        if isinstance(node, ast.List):
            return [self._eval(el, v) for el in node.elts]
        raise ExprError(f"niedozwolona konstrukcja: {type(node).__name__}")

    def __repr__(self) -> str:
        return f"Expr({self.text!r})"
