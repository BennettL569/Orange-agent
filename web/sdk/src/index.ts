export * from './types';
export * from './client';
export * from './sse';
export * from './normalize';
export * from './events.generated';
export type { ApiMethod, ApiPath, JsonRequest, JsonResponse, RequestBodyContract, Schemas } from './contract';
export type { EventContract } from './contract';

// The generated event module also exports a few domain value types (enums / nested models) that
// types.ts hand-writes for the API. Re-export those from types.ts explicitly so the public name stays
// the hand-written one instead of becoming ambiguous between the two `export *`s.
export type {
  CardConclusion,
  Conclusion,
  DefectCheck,
  Confidence,
  DimensionScore,
  DraftInfo,
  EvidenceType,
  JobState,
  JudgeScore,
  JudgmentRecord,
  PlanContent,
  PlannedItem,
  PlannedMetric,
  PlanValue,
  PointRevision,
  PointStatus,
  RatedView,
  RatingAnswer,
  ReasoningCheck,
  ReasoningReview,
  ReferencePdf,
  ReferenceResolution,
  Resources,
  ReviewCounterexample,
  ReviewDefect,
  RevisionChange,
  RigorItem,
  RunMark,
  ScoreReview,
  UserInputs,
  ValidationKind,
  VerdictJudge,
  VerdictNote,
  VerdictRank,
} from './types';
