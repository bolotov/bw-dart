# Dart Transpiler for [band-wagon](https://github.com/bolotov/band-wagon)

Transpiles Python AST to [Dart](https://dart.dev/) code.
Yes, you can use it in [Flutter](https://flutter.dev/) if you would manage to do that.

## Entry-Point & Script Strategy
- **Pattern B (Explicit Entry)**: Script targets emitted with `void main()`.

## LanguageTraits Configuration
- `static_separator`: `"."`
- `import_separator`: `"::"`
- `list_methods`: `{"append": "add"}`

## Build & Tooling
- Compiler: `dart run` / `dart compile`
- Formatter: `dart format`
