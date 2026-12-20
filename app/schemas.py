"""Modelos Pydantic para validação das requisições da API REST."""

from typing import Any, Dict, List, Optional
from pydantic import BaseModel


class CheckAuthPayload(BaseModel):
    api_id: int
    api_hash: str
    session_name: str


class SendCodePayload(BaseModel):
    api_id: int
    api_hash: str
    session_name: str
    phone: str


class VerifyCodePayload(BaseModel):
    code: str


class Verify2FAPayload(BaseModel):
    password: str


class InspectPayload(BaseModel):
    ref: str


class JobPayload(BaseModel):
    name: str = ""
    origin: str
    origin_title: str = ""
    destination: str
    destination_title: str = ""
    selected_origin_topics: List[int] = []
    dest_mode: str = "mirror"
    dest_single_target: Optional[Any] = None
    custom_topic_map: Dict[str, str] = {}
    speed_profile: str = "turbo_seguro"
    copy_profile: bool = False
    copy_icons: bool = True
    clean_hashtags: bool = False
    drop_author: bool = True
    only_media: bool = False


class BgPayload(BaseModel):
    data_url: str
