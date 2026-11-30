from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator


Code = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9-]{0,19}$")]


class Tray(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    code: Code
    in_grams: int = Field(ge=1, le=2_000_000)
    out_grams: int = Field(ge=0, le=2_000_000)


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    minimum_loss_per_mille: int = Field(ge=0, le=999)
    maximum_loss_per_mille: int = Field(ge=1, le=1000)
    history: list[Tray] = Field(max_length=150)
    arrivals: list[Tray] = Field(max_length=100)
    repairs: list[Tray] = Field(max_length=150)

    @model_validator(mode="after")
    def unique_policy(self):
        history, arrivals, repairs = ({t.code for t in rows} for rows in (self.history, self.arrivals, self.repairs))
        if any(len(keys) != len(rows) for keys, rows in (
            (history, self.history), (arrivals, self.arrivals), (repairs, self.repairs)
        )):
            raise ValueError("每个清单内托盘编号必须唯一")
        if history & arrivals or not repairs <= history or not (history or arrivals):
            raise ValueError("新入账须新编号，修订须指向历史托盘")
        if self.minimum_loss_per_mille > self.maximum_loss_per_mille:
            raise ValueError("失水上限必须不低于下限")
        return self
