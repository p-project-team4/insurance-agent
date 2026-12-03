"""실제 모듈을 교체 지점(ports.py)에 맞추는 어댑터.

- semantic.SemanticLayerInterpreter: semantic_layer.resolve → Interpretation (QueryInterpreter)
- nl2sql.Nl2SqlEngineAdapter: nl2sql_core.engine.compile_ir → EngineResult (QueryEngine, 골격)
"""
