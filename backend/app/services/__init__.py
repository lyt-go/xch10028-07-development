"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.site_register import SiteRegisterService
from app.services.trench_layout import TrenchLayoutService
from app.services.stratum_record import StratumRecordService
from app.services.artifact_register import ArtifactRegisterService
from app.services.feature_record import FeatureRecordService
from app.services.photography_log import PhotographyLogService
from app.services.drawing_archive import DrawingArchiveService
from app.services.soil_sample_tag import SoilSampleTagService
from app.services.dating_test import DatingTestService
from app.services.restoration_record import RestorationRecordService
from app.services.conservation_env import ConservationEnvService
from app.services.ceramic_typology import CeramicTypologyService
from app.services.daily_journal import DailyJournalService
from app.services.survey_mapping import SurveyMappingService
from app.services.field_report import FieldReportService
from app.services.academic_paper import AcademicPaperService
from app.services.cooperation_team import CooperationTeamService
from app.services.public_outreach import PublicOutreachService
from app.services.backfill_flow import BackfillFlowService

_backfill_flow = BackfillFlowService()

SERVICES: dict[str, BaseModuleService] = {
    "site_register": SiteRegisterService(),
    "trench_layout": TrenchLayoutService(),
    "stratum_record": StratumRecordService(),
    "artifact_register": ArtifactRegisterService(),
    "feature_record": FeatureRecordService(),
    "photography_log": PhotographyLogService(),
    "drawing_archive": DrawingArchiveService(),
    "soil_sample_tag": SoilSampleTagService(),
    "dating_test": DatingTestService(),
    "restoration_record": RestorationRecordService(),
    "conservation_env": ConservationEnvService(),
    "ceramic_typology": CeramicTypologyService(),
    "daily_journal": DailyJournalService(),
    "survey_mapping": SurveyMappingService(),
    "field_report": FieldReportService(),
    "academic_paper": AcademicPaperService(),
    "cooperation_team": CooperationTeamService(),
    "public_outreach": PublicOutreachService(),
    # 新增模块：回填流转（分格回填施工回执）
    "backfill_flow": _backfill_flow,
    # 兼容别名：同一服务实例、同一份 backfill_flow 数据，便于不同调用方按命名习惯分派
    "backfill_receipt": _backfill_flow,
    "backfill_record": _backfill_flow,
    "grid_backfill": _backfill_flow,
    "backfill_workflow": _backfill_flow,
    "回填流转": _backfill_flow,
    "分格回填施工回执": _backfill_flow,
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
