"""
Dart target language backend for bw.

Defines the `settings()` function that returns a configured LanguageSettings
object used for transpiling Python code to Dart.
"""

from typing import Mapping  # , Optional
import os

from bw.rewriters import (
    DocStringToCommentRewriter,
    FStringJoinRewriter,
    ComprehensionRewriter, GeneratorRewriter,
    IgnoredAssignRewriter,
    InferredAnnAssignRewriter,
    LoopElseRewriter,
    PrintBoolRewriter,
    PythonMainRewriter,
    UnpackScopeRewriter,
    WithToBlockTransformer,
)
from bw.config import Config
from bw.language import LanguageSettings
from .transpiler import DartIntegerDivRewriter, DartTranspiler


def settings(
    config: Config | None = None, env: Mapping[str, str] = os.environ
) -> LanguageSettings:
    # Build transpiler first to access its properties
    transpiler = DartTranspiler()

    # -------------------------------------------------------------------------
    # MARK:️ REWRITERS (Declarative Pipeline)
    # -------------------------------------------------------------------------

    # 1. Standard structural rewriters (pre-inference)
    rewriters = (
        PythonMainRewriter(transpiler),
        ComprehensionRewriter(transpiler), GeneratorRewriter(transpiler),
        FStringJoinRewriter(transpiler),
        DocStringToCommentRewriter(transpiler),
        WithToBlockTransformer(transpiler),
        IgnoredAssignRewriter(transpiler, unpack=True),
    )

    # 2. Finalization rewriters (post-inference)
    post_rewriters = (
        PrintBoolRewriter(transpiler),
        # Dart doesn't need StrStrRewriter
        UnpackScopeRewriter(transpiler),
        LoopElseRewriter(transpiler),
        InferredAnnAssignRewriter(transpiler),
        DartIntegerDivRewriter(transpiler),
    )

    return LanguageSettings(
        transpiler=transpiler,
        ext=".dart",
        display_name="Dart",
        indent="    ",
        formatter=(
            "dart",
            "format",
        ),
        rewriters=rewriters,
        transformers=(),  # Dart uses generic type inference from bw.inference
        post_rewriters=post_rewriters,
    )
