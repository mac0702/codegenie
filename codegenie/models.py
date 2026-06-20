from pydantic import BaseModel
from typing import Optional, List


class ProjectMap(BaseModel):
    tech_stack: List[str]
    has_package_json: bool = False
    has_requirements_txt: bool = False
    has_dockerfile: bool = False
    has_ci_workflow: bool = False
    dependencies: dict = {}
    dev_dependencies: dict = {}
    readme_excerpt: Optional[str] = None
    warnings: List[str] = []


class WishResult(BaseModel):
    matched_rule_id: Optional[str] = None
    root_cause: str
    confidence: int
    affected_component: Optional[str] = None
    fix_commands: List[str] = []
    prevention_tip: Optional[str] = None
    source: str  # "rule_engine" | "llm" | "none"


class AnalyzeResponse(BaseModel):
    session_id: str
    project_map: ProjectMap
    diagnoses: List[WishResult]
    no_errors_detected: bool = False


class VerifyResponse(BaseModel):
    session_id: str
    build_success: bool
    output_tail: str
    duration_seconds: float
    notes: Optional[str] = None
