from pydantic import BaseModel


class InvalidField(BaseModel):
    loc: list[str | int]
    type: str
    msg: str


class InvalidInput(BaseModel):
    detail: str | list[InvalidField]
