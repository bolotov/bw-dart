import ast
from typing import Any, Sequence

from bw.ast_predicates import (
    is_void_function,
    is_mutable,
    is_number,
    defined_before,
)
from bw.base_types import LanguageTraits
from bw.ast_utils import get_id
from bw.ast_helpers import get_scopes, find_variable_definition
from bw.indentation import IndentationMixin
from bw.inference import get_inferred_type
from .clike import DartTranspilerBase

from .plugins import (
    ATTR_DISPATCH_TABLE,
    CLASS_DISPATCH_TABLE,
    CONSTANTS_MAP,
    DISPATCH_MAP,
    FUNC_DISPATCH_TABLE,
    MODULE_DISPATCH_TABLE,
    SMALL_DISPATCH_MAP,
    SMALL_USINGS_MAP,
)


class DartIntegerDivRewriter(ast.NodeTransformer):
    def __init__(self, transpiler: Any):
        super().__init__()
        self.transpiler = transpiler

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST | str | None:
        self.generic_visit(node)

        if isinstance(node.op, ast.Div):
            left_type = get_id(get_inferred_type(node.left))
            right_type = get_id(get_inferred_type(node.right))

            if {left_type, right_type} == {"int"}:
                self.transpiler.meta(node).use_integer_div = True

        return node


class DartTranspiler(DartTranspilerBase, IndentationMixin):
    _default_type = "var"
    _constants_map = CONSTANTS_MAP
    _traits = LanguageTraits(
        list_methods={"append": "add"},
        enum_separator=".",
        import_separator="::",
    )
    _enum_separator = "."

    def __init__(self, indent: str | None = None):

        super().__init__()
        IndentationMixin.__init__(
            self, indent_unit=indent if indent else "    "
        )
        self._temp = 0
        self._dispatch_map = DISPATCH_MAP
        self._small_dispatch_map = SMALL_DISPATCH_MAP
        self._small_usings_map = SMALL_USINGS_MAP
        self._func_dispatch_table = FUNC_DISPATCH_TABLE
        self._attr_dispatch_table = ATTR_DISPATCH_TABLE
        self._class_dispatch_table = CLASS_DISPATCH_TABLE
        self._main_signature_arg_names = ["argv"]

    def _get_temp(self):
        self._temp += 1
        return f"__tmp{self._temp}"

    def usings(self) -> str:
        """Generate Dart import statements."""
        usings = self.get_usings()
        uses = "\n".join(f"import '{mod}';" for mod in usings)
        return f"// @dart=3.4\n{uses}" if uses else ""

    def visit_FunctionDef(self, node: ast.FunctionDef) -> str:
        body = "\n".join([self.visit(n) for n in node.body])
        node_args = node.args
        typenames = self.visit(node_args)[0]
        args = self.visit(node_args)[1]

        args_list: list[str] = []
        if len(args) and self.meta(node).self_type:
            # implicit this
            typenames = typenames[1:]
            args = args[1:]

        is_python_main = self.meta(node).python_main

        type_decls: list[str] = []
        index = 0
        for i in range(len(args)):
            typename = typenames[i]
            arg = args[i]
            if is_python_main and arg == "argc":
                continue

            if typename == "T":
                typename = f"T{index}"
                type_decls.append(typename)
                index += 1
            args_list.append(f"{typename} {arg}")

        return_type = ""
        if not is_void_function(node):
            if node.returns:
                tfa = self.typename_from_annotation(node, attr="returns")
                if tfa != self._default_type:
                    return_type = f"{tfa}"
            if not return_type:
                return_type = "RT"
                type_decls.append("RT")

        template = ""
        if len(type_decls) > 0:
            type_decls_str = ", ".join(type_decls)
            template = f"<{type_decls_str}>"

        args_joined = ", ".join(args_list)
        funcdef = f"{return_type} {node.name}{template}({args_joined}) {{"
        return funcdef + "\n" + body + "}\n\n"

    def visit_Return(self, node: ast.Return) -> str:
        node_value = getattr(node, "value", None)
        if node_value:
            return f"return {self.visit(node_value)};"
        return "return;"

    def visit_arg(
            self, node: ast.arg
    ) -> tuple[str | None, str] | tuple[str, str | None]:
        arg_id: str | None = get_id(node)
        if arg_id == "self":
            return None, "self"
        typename = "T"
        if self.meta(node).annotation:
            typename = str(self.typename_from_annotation(node))
        return typename, arg_id

    def visit_Lambda(self, node: ast.Lambda) -> str:
        _, args = self.visit_arguments(node.args)
        args_string = ", ".join(args)
        body = self.visit(node.body)
        return f"({args_string}) => {body}"

    def visit_Attribute(self, node: ast.Attribute) -> str:
        return super().visit_Attribute(node)

    def visit_Call(self, node: ast.Call) -> str:
        fname = self.visit(node.func)
        vargs: list[str] = []

        if node.args:
            vargs += [self.visit(a) for a in node.args]
        if node.keywords:
            vargs += [self.visit(kw.value) for kw in node.keywords]

        ret = self._dispatch(node, fname, vargs)
        if ret is not None:
            return ret
        if vargs:
            args = ", ".join(vargs)
        else:
            args = ""
        return f"{fname}({args})"

    def visit_For(self, node: ast.For) -> str:
        target = self.visit(node.target)
        it = self.visit(node.iter)
        buf = [f"for (final {target} in {it}) {{"]
        buf.extend([self.visit(c) for c in node.body])
        buf.append("}")
        return "\n".join(buf)

    def render_bytes(self, value: bytes) -> str:
        # Dart: convert bytes to quoted string
        # (replace single quotes with double)
        bytes_str = f"{value!r}"
        return bytes_str.replace("'", '"')

    def visit_Compare(self, node: ast.Compare) -> str:
        left = self.visit(node.left)
        right = self.visit(node.comparators[0])
        right_node = node.comparators[0]
        right_meta = self.meta(right_node)
        if right_meta.annotation is not None:
            self.generic_typename_from_annotation(right_node)
            ann = right_meta.annotation
            value_type = self.meta(ann).generic_container_type
            if value_type and value_type[0] == "Dict":
                right += ".keys"

        if right.endswith(".keys()") or right.endswith(".values()"):
            right = right[:-2]

        if isinstance(node.ops[0], ast.In):
            return f"{right}.contains({left})"
        elif isinstance(node.ops[0], ast.NotIn):
            return f"!({right}.contains({left}))"
        elif isinstance(node.ops[0], ast.Eq):
            node_left_annotation = self.meta(node.left).annotation
            if node_left_annotation is not None:
                self.generic_typename_from_annotation(node.left)
                value_type = getattr(
                    node_left_annotation, "generic_container_type", None
                )
                if value_type and value_type[0] == "List":
                    self._usings.add("package:collection/collection.dart")
                    return f"DeepCollectionEquality().equals({left}, {right})"

        return super().visit_Compare(node)

    def visit_Name(self, node: ast.Name) -> str:
        exception_name_map = {
            "ZeroDivisionError": "IntegerDivisionByZeroException"
        }
        if node.id == "None":
            return "null"
        elif node.id in exception_name_map:
            return exception_name_map[node.id]
        else:
            return super().visit_Name(node)

    def visit_If(self, node: ast.If, use_parens: bool = True) -> str:
        node_meta = self.meta(node)
        body_vars = {
            vid for v in (node_meta.body_vars or []) if (vid := get_id(v)) is not None
        }
        or_else_vars = {
            vid for v in (node_meta.orelse_vars or []) if (vid := get_id(v)) is not None
        }
        node_meta.common_vars = body_vars.intersection(or_else_vars)

        var_definitions = []
        for cv in node_meta.common_vars:
            typename = "var"
            definition = find_variable_definition(get_scopes(node), cv)
            if definition is not None:
                cv_annotation = self.meta(definition).annotation
                if cv_annotation is not None:
                    typename = self.visit(cv_annotation)

            var_definitions.append((typename, cv))
        declarations = "\n".join(
            [f"{typename} {cv};" for typename, cv in var_definitions]
        )

        return declarations + "\n\n" + super().visit_If(node)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> str:
        if isinstance(node.op, ast.USub):
            if isinstance(node.operand, ast.Call) or is_number(node.operand):
                # Shortcut if parenthesis are not needed
                return f"-{self.visit(node.operand)}"
            else:
                return f"-({self.visit(node.operand)})"
        else:
            return super().visit_UnaryOp(node)

    def _render_class_template(
        self, node: ast.ClassDef, fields: list[str], body: list[str]
    ) -> str:
        declarations = self.meta(node).declarations or {}
        is_dataclass = self.meta(node).is_dataclass or False
        if is_dataclass:
            args = [arg for arg in declarations.keys()]
            args_joined = ", ".join([f"this.{arg}" for arg in args])
            constructor = f"{node.name}({args_joined}) {{}}"
            body = [constructor] + body

        fields_joined = "\n".join(fields)
        body_joined = "\n".join(body)
        return f"class {node.name} {{\n{fields_joined}\n\n {body_joined}\n}}\n"

    def visit_IntEnum(self, node: ast.ClassDef) -> str:
        enum_fields = self._prepare_enum_fields(node, auto_style="auto()")
        fields = [f"{member}" if val == "auto()" else f"{member}({val})" for member, val in enum_fields]
        fields_joined = ",\n".join(fields)
        return f"enum {node.name} {{\n{fields_joined};\n\n}}\n\n"

    def visit_StrEnum(self, node: ast.ClassDef) -> str:
        fields: list[str] = []
        sca = self.meta(node).class_assignments
        node_class_assignments = sca if sca is not None else {}

        for member, var_node in node_class_assignments.items():
            var_str = self.visit(var_node)
            if var_str == "auto()":
                fields.append(f"{member}")
            else:
                fields.append(f"{member}({var_str})")
        fields_joined = ",\n".join(fields)
        constructor = f"const {node.name}(this.__private);\n"
        constructor += "final String __private;"
        return f"enum {node.name} {{\n{fields_joined};\n{constructor}}}\n\n"

    def visit_IntFlag(self, node: ast.ClassDef) -> str:
        fields: list[str] = []
        sca = self.meta(node).class_assignments
        node_class_assignments = sca if sca is not None else {}

        for member, var_node in node_class_assignments.items():
            var_str = self.visit(var_node)
            if var_str == "auto()":
                fields.append(f"{member}")
            else:
                fields.append(f"{member}({var_str})")
        fields_joined = ",\n".join(fields)
        constructor = f"const {node.name}(this.__private);\n"
        constructor += "final int __private;"
        return f"enum {node.name} {{\n{fields_joined};\n{constructor}}}\n\n"

    def _import(self, name: str) -> str:
        return f'import "{name}";'

    def _import_from(
            self, module_name: str, names: Sequence[str], level: int = 0
    ) -> str:
        res = []
        for name in names:
            lookup = f"{module_name}.{name}"
            if lookup in MODULE_DISPATCH_TABLE:
                dispatch_val = MODULE_DISPATCH_TABLE[lookup]
                if isinstance(dispatch_val, (list, tuple)) and len(dispatch_val) >= 2:
                    dart_module_name, dart_name = dispatch_val[0], dispatch_val[1]
                else:
                    dart_module_name, dart_name = str(dispatch_val), name
                dart_module_name = self._traits.format_import_path(
                    dart_module_name
                )
                res.append(f"import {dart_module_name};  // {dart_name}")
            else:
                mod_path = self._traits.format_import_path(module_name)
                res.append(f'import "{mod_path}";  // {name}')
        return "\n".join(res)

    def visit_List(self, node: ast.List) -> str:
        if len(node.elts) > 0:
            elements = [self.visit(e) for e in node.elts]
            elements_str = ", ".join(elements)
            return f"[{elements_str}]"

        else:
            return "[]"

    def visit_Dict(self, node: ast.Dict) -> str:
        keys = [self.visit(k) for k in node.keys]
        values = [self.visit(v) for v in node.values]
        kv_pairs = ", ".join([f"{k} : {v}" for k, v in zip(keys, values)])
        return f"{{{kv_pairs}}}"

    def visit_Subscript(self, node: ast.Subscript) -> str:
        value = self.visit(node.value)
        index = self.visit(node.slice)
        if self.meta(node).is_annotation:
            if value in self._container_type_map:
                value = self._container_type_map[value]
            if value == "Tuple":
                return f"({index})"
            return f"{value}<{index}>"
        if self.meta(node).lhs:
            return f"{value}[{index}]"
        return f'({value}[{index}] ?? (throw Exception("key not found")))'

    def visit_Slice(self, node: ast.Slice) -> str:
        lower = ""
        if node.lower:
            lower = self.visit(getattr(node, "lower"))
        upper = ""
        if node.upper:
            upper = self.visit(getattr(node, "upper"))

        return f"{lower}..{upper}"

    def visit_Tuple(self, node: ast.Tuple) -> str:
        elts = ", ".join(self.visit(e) for e in node.elts)
        if hasattr(node, "is_annotation"):
            return elts
        return f"({elts})"

    def visit_Raise(self, node: ast.Raise) -> str:
        if node.exc is not None:
            return f"throw new {self.visit(node.exc)};"
        return "throw new Exception();"

    def visit_Try(
            self, node: ast.Try, finally_body: list[ast.stmt] | None = None
    ) -> str:
        buf = ["try {"]
        buf.extend([self.visit(child) for child in node.body])
        buf.append("}")

        for handler in node.handlers:
            buf.append(self.visit(handler))

        if node.finalbody:
            buf.append("finally {")
            buf.extend([self.visit(child) for child in node.finalbody])
            buf.append("}")

        return "\n".join(buf)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> str:
        buf: list[str] = []
        if node.type:
            type_str = self.visit(node.type)
            catch_str = ""
            if node.name:
                catch_str = f" catch({node.name})"
            buf.append(f"on {type_str}{catch_str} {{")
        else:
            buf.append("catch(e) {")
        buf.extend([self.visit(child) for child in node.body])
        buf.append("}")
        return "\n".join(buf)

    def visit_Assert(self, node: ast.Assert) -> str:
        condition = self.visit(node.test)
        return f"assert({condition});"

    def visit_AnnAssign(self, node: ast.AnnAssign) -> str:
        target = self.visit(node.target)
        type_str = self.typename_from_annotation(node)
        val = self.visit(node.value) if node.value is not None else "null"
        return f"{type_str} {target} = {val};"

    def _visit_AssignOne(self, node: ast.AST, target: ast.AST) -> str:
        # REFACTORED: Use match/case; fix hardcoded "int, int" cookiecutter
        # bug in Tuple case; defensive scope access
        kw = "var" if is_mutable(get_scopes(node), get_id(target)) else "final"

        value_node = getattr(node, "value", None)
        value = self.visit(value_node) if value_node else ""

        match target:
            case ast.Tuple():
                # Tuple unpacking - FIX: was hardcoded "int, int", now properly infers types
                self._usings.add("package:tuple/tuple.dart")
                elts = [self.visit(e) for e in target.elts]
                vta = self.typename_from_annotation(value_node) if value_node else "dynamic"
                value_types = "dynamic, dynamic"
                if isinstance(vta, str) and "<" in vta:
                    value_types = vta.split("<", 1)[1].rsplit(">", 1)[0]
                elif isinstance(vta, list):
                    value_types = ", ".join(vta)

                count = len(elts)
                tmp_var = self._get_temp()
                buf = [f"{kw} {tmp_var} = Tuple{count}<{value_types}>{value};"]
                for i, elt in enumerate(elts):
                    buf.extend([f"{elt} = {tmp_var}.item{i+1};"])
                return "\n".join(buf)

            case ast.Subscript() | ast.Attribute():
                # Container/attribute assignment
                target_str = self.visit(target)
                return f"{target_str} = {value};"

            case ast.Name():
                # Variable assignment
                scopes = get_scopes(node)
                definition: ast.Name | None = None
                parent_scopes = getattr(scopes, "parent_scopes", None)

                if scopes and parent_scopes is not None:
                    definition = parent_scopes.find(get_id(target))
                if definition is None and scopes and hasattr(scopes, "find"):
                    definition = scopes.find(get_id(target))

                # Check if we're in an If statement's common_vars
                if scopes and isinstance(scopes[-1], ast.If):
                    outer_if = scopes[-1]
                    target_id = self.visit(target)
                    if target_id in (self.meta(outer_if).common_vars or set()):
                        return f"{kw} {target_id} = {value};"

                if definition is not None and defined_before(definition, node):
                    # Variable already defined, reassign
                    target_str = self.visit(target)
                    return f"{target_str} = {value};"
                else:
                    # New variable declaration
                    typename = self.typename_from_annotation(target)
                    target_str = self.visit(target)

                    if typename != self._default_type:
                        if kw == self._default_type:
                            return f"{typename} {target_str} = {value};"
                    else:
                        return f"{kw} {target_str} = {value};"

                    return f"{kw} {typename} {target_str} = {value};"

            case _:
                # Fallback
                target_str = self.visit(target)
                return f"{kw} {target_str} = {value};"

    def visit_Print(self, node: ast.AST) -> str:
        buf: list[str] = []
        for n in getattr(node, "values", []):  # WAS: for n in node.values:
            value = self.visit(n)
            buf.append(f'println("{{:?}}",{value})')
        return "\n".join(buf)

    def handle_comprehension_generator(
            self,
            generator: ast.comprehension,
            elt_expr: str,
            is_eager: bool = True,
    ) -> str:
        """
        Generate Dart code for comprehension using .where().map() chains.

        Dart idiom: `items.where((x) => x > condition).map((x) => x * 2)`

        Args:
            generator: ast.comprehension
            elt_expr: transpiled element expression
            is_eager: eagerness flag

        Returns:
            str: Dart Iterable chain
        """
        target = self.visit(generator.target)
        iter_expr = self.visit(generator.iter)

        filters_code = iter_expr
        if generator.ifs:
            for fif in generator.ifs:
                condition = self.visit(fif)
                filters_code += f".where(({target}) => {condition})"

        map_code = f".map(({target}) => {elt_expr})"
        return filters_code + map_code

    def _finalize_comprehension(
            self,
            code: str,
            collection_type: str,
            is_eager: bool = True,
    ) -> str:
        """
        Finalize Dart comprehension. Dart Iterables are lazy; materialize if needed.

        Args:
            code: Intermediate chain code
            collection_type: "list", "set", or "generator"
            is_eager: True to materialize, False to keep lazy

        Returns:
            str: Final Dart code
        """
        if collection_type == "list":
            return f"{code}.toList()"

        elif collection_type == "set":
            return f"{code}.toSet()"

        elif collection_type == "generator":
            # Keep as Iterable (lazy) for generators
            return code

        return code

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> str:
        elt = self.visit(node.elt)
        generator = node.generators[0]
        target = self.visit(generator.target)
        iter_expr = self.visit(generator.iter)

        filters_code = iter_expr
        if generator.ifs:
            for fif in generator.ifs:
                condition = self.visit(fif)
                filters_code += f".where(({target}) => {condition})"

        map_code = f".map(({target}) => {elt})"
        return f"{filters_code}{map_code}"

    def visit_ListComp(self, node: ast.ListComp) -> str:
        code = self._visit_comprehension_nodes(node, is_eager=True)
        return self._finalize_comprehension(code, "list", is_eager=True)

    def visit_Global(self, node: ast.Global) -> str:
        names_str = ", ".join(node.names)
        return f"//global {names_str}"

    def visit_Starred(self, node: ast.Starred) -> str:
        return f"starred!({self.visit(node.value)})/*unsupported*/"

    def visit_Set(self, node: ast.Set) -> str:
        elements = [self.visit(e) for e in node.elts]
        elements_str = ", ".join(elements)
        return f"new Set.from([{elements_str}])"

    def visit_IfExp(self, node: ast.IfExp) -> str:
        body = self.visit(node.body)
        or_else = self.visit(node.orelse)
        test = self.visit(node.test)
        return f"{test}? ({body}) : ({or_else})"
