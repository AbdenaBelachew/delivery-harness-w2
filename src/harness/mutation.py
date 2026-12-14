"""AST mutation engine: enumerate and apply single-site mutations to Python source (planted bugs)."""
import ast

CMP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq}
BIN = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult, ast.Div: ast.Mult}
BOOL = {ast.And: ast.Or, ast.Or: ast.And}


class _M(ast.NodeTransformer):
    """target=None: enumerate sites only. target=k: apply the k-th site. Traversal order is identical in both modes."""
    def __init__(self, target=None):
        self.n, self.target, self.sites, self.applied = 0, target, [], None

    def _hit(self, node, desc) -> bool:
        i = self.n; self.n += 1
        self.sites.append({"idx": i, "line": getattr(node, "lineno", 0), "desc": desc})
        if i == self.target:
            self.applied = desc
            return True
        return False

    def visit_Compare(self, node):
        self.generic_visit(node)
        for k, op in enumerate(node.ops):
            new = CMP.get(type(op))
            if new and self._hit(node, f"{type(op).__name__} -> {new.__name__}"):
                node.ops[k] = new()
        return node

    def visit_BinOp(self, node):
        self.generic_visit(node)
        new = BIN.get(type(node.op))
        if new and self._hit(node, f"{type(node.op).__name__} -> {new.__name__}"):
            node.op = new()
        return node

    def visit_BoolOp(self, node):
        self.generic_visit(node)
        new = BOOL.get(type(node.op))
        if new and self._hit(node, f"{type(node.op).__name__} -> {new.__name__}"):
            node.op = new()
        return node

    def visit_UnaryOp(self, node):
        self.generic_visit(node)
        if isinstance(node.op, ast.Not) and self._hit(node, "remove `not`"):
            return node.operand
        return node

    def visit_Constant(self, node):
        if isinstance(node.value, bool):
            if self._hit(node, f"{node.value} -> {not node.value}"):
                return ast.copy_location(ast.Constant(not node.value), node)
        elif isinstance(node.value, int):
            if self._hit(node, f"{node.value} -> {node.value + 1}"):
                return ast.copy_location(ast.Constant(node.value + 1), node)
        return node


def sites(source: str) -> list[dict]:
    m = _M(); m.visit(ast.parse(source)); return m.sites


def mutate(source: str, idx: int) -> tuple[str, str]:
    m = _M(idx); tree = m.visit(ast.parse(source))
    if m.applied is None:
        raise IndexError(idx)
    return ast.unparse(ast.fix_missing_locations(tree)), m.applied
