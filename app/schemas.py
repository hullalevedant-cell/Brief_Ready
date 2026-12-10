from typing import Literal
from pydantic import BaseModel, Field


class FieldItem(BaseModel):
    key: str = Field(description="One of the field keys given in the prompt")
    value: str = Field(description="Short plain summary of what the customer said, with nothing added")
    quote: str = Field(description="Exact words copied from the customer's message")
    clarity: Literal["clear", "vague"] = Field(description="'vague' if two people could read it differently")
    vague_reason: str = Field(default="", description="Which words are vague, if clarity is 'vague'")


class Extraction(BaseModel):
    items: list[FieldItem] = Field(default_factory=list)
    general_agreement: bool = Field(default=False, description="Reply only says yes/ok without specifics")
    note: str = ""


class QuestionOut(BaseModel):
    key: str
    question: str


class QuestionSet(BaseModel):
    questions: list[QuestionOut]


class EmailParts(BaseModel):
    subject: str
    intro: str
    closing: str


class Verdict(BaseModel):
    key: str
    verdict: Literal["clear", "ambiguous"]
    reason: str = ""


class VerdictSet(BaseModel):
    verdicts: list[Verdict] = Field(default_factory=list)
    general_agreement_only: bool = False
    note: str = ""
