"""Schema of the task produced by the Advisor and approved by the user."""
from pydantic import BaseModel, Field


class QueryFamily(BaseModel):
    name: str
    scopus_query: str
    notes: str = ""


class Task(BaseModel):
    question: str
    scope_in: list[str] = Field(default_factory=list)
    scope_out: list[str] = Field(default_factory=list)
    inclusion: list[str] = Field(default_factory=list)
    exclusion: list[str] = Field(default_factory=list)
    queries: list[QueryFamily] = Field(default_factory=list)
    seeds: list[str] = Field(default_factory=list)
    extract_fields: list[str] = Field(default_factory=list)
    stages: list[str] = Field(
        default_factory=lambda: ["search", "screen", "fetch", "index", "extract", "review", "verify", "synthesize"]
    )
