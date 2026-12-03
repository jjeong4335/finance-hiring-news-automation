"""Data shapes for one extracted personnel move.

Pydantic checks that the AI's JSON has the right fields and types.
If the AI returns something malformed, validation fails instead of
bad data silently reaching the database.
"""

from typing import Literal, Optional

from pydantic import BaseModel, Field

MovementType = Literal[
    "new_hire",
    "departure",
    "promotion",
    "internal_move",
    "retirement",
    "other",
]


class PersonMove(BaseModel):
    full_name: str = Field(description="Person's full name exactly as written")
    previous_firm: Optional[str] = Field(None, description="Firm they left, or null")
    previous_title: Optional[str] = Field(None, description="Title before the move, or null")
    new_firm: Optional[str] = Field(None, description="Firm they joined or stay at, or null")
    new_title: Optional[str] = Field(None, description="Title after the move, or null")
    desk_or_team: Optional[str] = Field(None, description="Desk, team, business line or practice, or null")
    is_financial_services: Optional[bool] = Field(
        None, description="True if the firm the person joins or leaves is a financial-services firm "
                          "(bank, asset/wealth manager, hedge fund, private equity, broker, insurer); "
                          "False for other industries; null if unclear")
    movement_type: MovementType
    effective_date: Optional[str] = Field(
        None, description="When the move happened or takes effect, as written (e.g. '2025', 'March 1, 2027'), or null")
    is_background: Optional[bool] = Field(
        None, description="True if this is an earlier move mentioned only as context, not the news the article reports")
    location: Optional[str] = Field(None, description="City or region if stated, or null")
    evidence: str = Field(description="Short exact quote from the article that supports this move")
    needs_review: bool = Field(False, description="True if rumored, ambiguous or uncertain")
    review_reason: Optional[str] = Field(None, description="Why a human should check this, or null")


class ExtractionResult(BaseModel):
    """The AI returns a list because one article can mention 0, 1 or many moves."""

    moves: list[PersonMove]


class HeadlineCheck(BaseModel):
    index: int = Field(description="Number of the headline in the list")
    is_finance_people_move: bool = Field(
        description="True if the headline (and summary) reports a person changing jobs at a financial-services firm")
    reason: str = Field(description="A few words explaining the decision")


class HeadlineChecks(BaseModel):
    results: list[HeadlineCheck]
