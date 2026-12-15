"""Validated settings shared by the native resume-tool API and workers."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Weights(BaseModel):
    experience: float = Field(default=35, ge=0, le=1000)
    projects: float = Field(default=35, ge=0, le=1000)
    github: float = Field(default=20, ge=0, le=1000)
    certifications: float = Field(default=0, ge=0, le=1000)
    listed: float = Field(default=10, ge=0, le=1000)
    model_config = ConfigDict(allow_inf_nan=False)


class PriorityWeights(BaseModel):
    github: float = Field(default=50, ge=0, le=1000)
    project: float = Field(default=30, ge=0, le=1000)
    experience: float = Field(default=20, ge=0, le=1000)
    model_config = ConfigDict(allow_inf_nan=False)


class CandidateInput(BaseModel):
    text: str = Field(default="", max_length=5_000_000)
    input_type: Literal["resumes", "github", "results"] = "resumes"
    columns: dict[str, str] = Field(default_factory=dict, max_length=4)


class ShortlistInput(CandidateInput):
    title: str = Field(default="", max_length=200)
    job_id: str | None = Field(default=None, max_length=100)
    source_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    job_description: str = Field(default="", max_length=20000)
    must_have: str = Field(default="", max_length=3000)
    good_to_have: str = Field(default="", max_length=3000)
    top_n: int = Field(default=20, ge=1, le=500)
    analyse_resumes: bool = True
    github: bool = False
    rank: bool = True
    placement: bool = False
    placement_sheet: str = Field(default="", max_length=300)
    weights: Weights = Field(default_factory=Weights)
    count_github: bool = True
    advanced_ranking: bool = False
    priority_weights: PriorityWeights = Field(default_factory=PriorityWeights)
    technology_threshold: float = Field(default=60, ge=0, le=100)
    min_matching_projects: int = Field(default=2, ge=0, le=20)
    workers: int = Field(default=4, ge=1, le=50)
    engine: Literal["regex", "flashtext"] = "regex"
    extra_technologies: str = Field(default="", max_length=10000)
    run_tech: bool = True
    run_projects: bool = True
    include_raw: bool = False
    reuse_progress: bool = True
    use_gemini: bool = False
    gemini_max_calls: int = Field(default=500, ge=1, le=5000)
    scan_method: Literal["api", "hybrid", "clone"] = "api"
    github_parallel_requests: int = Field(default=20, ge=1, le=32)
    skip_forks: bool = True
    all_profiles: bool = False
    max_repos: int = Field(default=100, ge=10, le=500)
    initial_repo_budget: int = Field(default=15, ge=1, le=500)
    exhaustive_github: bool = False
    relevance_requirements: str = Field(default="", max_length=3000)
    blocked_accounts: str = Field(default="", max_length=3000)
    model_config = ConfigDict(allow_inf_nan=False)

    @model_validator(mode="after")
    def valid_steps(self):
        if not any((self.analyse_resumes, self.github, self.rank, self.placement)):
            raise ValueError("Choose at least one step.")
        if self.analyse_resumes and self.input_type != "resumes" and not self.source_id:
            raise ValueError("Resume analysis needs resume links. Untick it when using saved results or GitHub links.")
        if not self.analyse_resumes and self.input_type == "resumes" and not self.source_id:
            raise ValueError("Choose GitHub links or saved results when resume analysis is off.")
        if self.rank:
            effective = self.weights.model_dump()
            if not self.count_github:
                effective["github"] = 0
            if sum(effective.values()) <= 0:
                raise ValueError("At least one active ranking weight must be positive.")
        if self.advanced_ranking and sum(self.priority_weights.model_dump().values()) <= 0:
            raise ValueError("At least one advanced evidence weight must be positive.")
        return self


class FilterInput(BaseModel):
    column: str = Field(max_length=200)
    logic: Literal["contains", "not_contains", "in_list", "not_in_list", "is_empty", "not_empty",
                   "num_ge", "num_le", "num_eq", "num_between"] = "contains"
    values: list[str] = Field(default_factory=list, max_length=5000)
    match: Literal["item", "word", "substring"] = "item"
    combine: Literal["AND", "OR"] = "OR"
    low: float | None = None
    high: float | None = None
    phone_mode: bool = False
    technology_aliases: bool = True
    model_config = ConfigDict(allow_inf_nan=False)


class ResultQuery(BaseModel):
    filters: list[FilterInput] = Field(default_factory=list, max_length=30)
    combine: Literal["AND", "OR"] = "AND"
    search: str = Field(default="", max_length=200)
    top_only: bool = False
    reviewed_only: bool = False
    sort: Literal["rank", "priority_rank", "final_rank", "phone"] = "rank"
    columns: list[str] = Field(default_factory=list, max_length=200)
    include_diagnostics: bool = True
    include_raw: bool = False
    excel_phone: bool = False
    limit: int = Field(default=50, ge=1, le=500)
    skip: int = Field(default=0, ge=0)


class ReviewInput(BaseModel):
    count: int = Field(ge=1, le=500)
    wanted: int = Field(ge=1, le=500)
