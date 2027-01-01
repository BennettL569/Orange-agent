/**
 * Compile-time link between the hand-written API types (types.ts) and the server's OpenAPI schema
 * (`openapi.json` → `generated.ts`, `pnpm --dir web/sdk gen:types`; `pnpm typecheck` regenerates it).
 *
 * - Every request body the client sends must be assignable to the server's request model: when the
 *   server renames, removes or retypes a field the web typecheck fails here.
 * - Responses are mostly `dict[str, Any]` in the schema, so their shapes stay hand-written
 *   (types.ts) and are made safe at runtime by normalize.ts; {@link JsonResponse} exposes the
 *   generated response type of an operation for the places that want it.
 *
 * The runtime counterpart (sdk/test/contract.test.ts) checks that every endpoint the client calls
 * exists in openapi.json.
 */
import type { components, paths } from './generated';
import type { EventDataByType, TypedOrangeEvent } from './events.generated';
import type { JobProgressEventData, OrangeEvent } from './types';
import type {
  AcceptReviewRequest,
  AddPointRequest,
  ConfirmPointRequest,
  ImportPointsRequest,
  JudgementView,
  NextToRate,
  PointPatch,
  RateRequest,
  RatingResult,
  SkipRatingRequest,
  UploadPointPdfRequest,
  AddProviderRequest,
  EditProviderRequest,
  TestProviderRequest,
  AddReferenceRequest,
  AnswerRequest,
  CheckRetractionsRequest,
  FetchFulltextRequest,
  ImportReferencesRequest,
  AppConfigPatch,
  CacheMoveRequest,
  ChartRequest,
  CiteSupportPaperRequest,
  RenameConversationRequest,
  OverrideSkillRequest,
  KeepSkillRequest,
  ConfirmScriptsRequest,
  ConfigPatch,
  CreatePaperRequest,
  ExploreDepth,
  ExternalReviewRequest,
  LockPlanRequest,
  MatchPlanRequest,
  SavePlanRequest,
  ImportDatasetRequest,
  ImportRunRequest,
  MarkPaperRequest,
  MarkRunRequest,
  OpenWorkspaceRequest,
  OutlineActionRequest,
  PackRequest,
  PointActionRequest,
  PutDirectionRequest,
  PutRoutingRequest,
  RegisterDatasetRequest,
  RegisterFigureRequest,
  ReproRequest,
  SaveApiRequest,
  SaveComputeBackendRequest,
  SelectSubDirectionsRequest,
  ReviewPaperRequest,
  RollbackRequest,
  SaveOutlineRequest,
  SetProviderKeyRequest,
  StartJobRequest,
  TableRequest,
  TaskModels,
  UpdateDatasetRequest,
  WritePaperRequest,
} from './types';

export type { components, paths } from './generated';

/** Request/response models generated from the server's Pydantic models. */
export type Schemas = components['schemas'];

/** Paths of the API (with the `/api` prefix), e.g. `/api/workspaces/{ws}/points`. */
export type ApiPath = keyof paths;
export type ApiMethod = 'get' | 'put' | 'post' | 'patch' | 'delete';

type Operation<P extends ApiPath, M extends ApiMethod> = NonNullable<paths[P][M]>;

/** JSON body of the first 2xx response of an operation (`unknown` when it has none). */
export type JsonResponse<P extends ApiPath, M extends ApiMethod> =
  Operation<P, M> extends { responses: infer R }
    ? R extends { 200: { content: { 'application/json': infer J } } }
      ? J
      : R extends { 201: { content: { 'application/json': infer J } } }
        ? J
        : R extends { 202: { content: { 'application/json': infer J } } }
          ? J
          : unknown
    : unknown;

/** JSON request body of an operation. */
export type JsonRequest<P extends ApiPath, M extends ApiMethod> =
  Operation<P, M> extends { requestBody?: { content: { 'application/json': infer B } } } ? B : never;

/** Fails to compile unless `T` is assignable to `U`. */
type Assignable<T extends U, U> = T;

/**
 * Request bodies of `client.ts` checked against the generated request models (a tuple so that the
 * checks count as used under `noUnusedLocals`).
 */
export type RequestBodyContract = [
  Assignable<OpenWorkspaceRequest, Schemas['OpenWorkspaceRequest']>,
  Assignable<{ code: string }, Schemas['SessionRequest']>,
  Assignable<AddPointRequest, Schemas['AddPointRequest']>,
  Assignable<ConfirmPointRequest, Schemas['ConfirmPointRequest']>,
  Assignable<ImportPointsRequest, Schemas['ImportPointsRequest']>,
  Assignable<UploadPointPdfRequest, Schemas['UploadPdfRequest']>,
  Assignable<UploadPointPdfRequest, JsonRequest<'/api/workspaces/{ws}/points:pdf', 'post'>>,
  Assignable<{ revision: number; patch: PointPatch }, Schemas['PatchPointRequest']>,
  Assignable<PointActionRequest, Schemas['PointActionRequest']>,
  Assignable<{ ids: string[]; depth?: ExploreDepth; revise?: boolean; models?: TaskModels }, Schemas['BatchVerifyRequest']>,
  Assignable<{ ids: string[]; withheld: boolean }, Schemas['WithholdRequest']>,
  Assignable<{ mine: boolean }, Schemas['ClaimRequest']>,
  Assignable<JudgementView, Schemas['JudgementView']>,
  Assignable<NextToRate, Schemas['NextToRate']>,
  Assignable<SkipRatingRequest, Schemas['SkipRatingRequest']>,
  Assignable<RateRequest, Schemas['RateRequest']>,
  Assignable<RatingResult, Schemas['RatingResult']>,
  Assignable<{ models?: TaskModels }, Schemas['ScanRequest']>,
  Assignable<AnswerRequest, Schemas['AnswerRequest']>,
  Assignable<PutDirectionRequest, Schemas['PutDirectionRequest']>,
  Assignable<SelectSubDirectionsRequest, Schemas['SelectSubdirectionsRequest']>,
  Assignable<StartJobRequest, Schemas['StartJobRequest']>,
  Assignable<PutRoutingRequest, Schemas['PutRoutingRequest']>,
  Assignable<AddProviderRequest, Schemas['AddProviderRequest']>,
  Assignable<EditProviderRequest, Schemas['EditProviderRequest']>,
  Assignable<TestProviderRequest, Schemas['TestProviderRequest']>,
  Assignable<SetProviderKeyRequest, Schemas['SetKeyRequest']>,
  Assignable<SaveApiRequest, Schemas['SaveApiRequest']>,
  Assignable<SaveComputeBackendRequest, Schemas['SaveBackendRequest']>,
  Assignable<{ self_hosted: boolean }, Schemas['SelfHostedRequest']>,
  Assignable<PackRequest, Schemas['PackRequest']>,
  Assignable<CreatePaperRequest, Schemas['CreatePaperRequest']>,
  Assignable<MarkPaperRequest, Schemas['MarkPaperRequest']>,
  Assignable<{ engine: 'auto' | 'texlive' | 'docker' | 'tectonic' }, Schemas['BuildRequest']>,
  Assignable<WritePaperRequest, Schemas['WriteRequest']>,
  Assignable<OutlineActionRequest, Schemas['OutlineRequest']>,
  Assignable<SaveOutlineRequest, Schemas['OutlineSaveRequest']>,
  Assignable<{ candidate: number }, Schemas['AcceptRequest']>,
  Assignable<ReviewPaperRequest, Schemas['ReviewRequest']>,
  Assignable<CiteSupportPaperRequest, Schemas['CiteSupportRequest']>,
  Assignable<AcceptReviewRequest, Schemas['AcceptReviewRequest']>,
  Assignable<CacheMoveRequest, Schemas['CacheMoveRequest']>,
  Assignable<RollbackRequest, Schemas['RollbackRequest']>,
  Assignable<AddReferenceRequest, Schemas['AddReferenceRequest']>,
  Assignable<{ points: string[]; keys?: string[] }, Schemas['ReferencesFromPointsRequest']>,
  Assignable<CheckRetractionsRequest, Schemas['CheckRetractionsRequest']>,
  Assignable<{ content_base64: string }, Schemas['ImportPreviewRequest']>,
  Assignable<ImportReferencesRequest, Schemas['ImportReferencesRequest']>,
  Assignable<{ citekeys: string[] }, Schemas['VerifyReferencesRequest']>,
  Assignable<{ note: string; revision?: number }, Schemas['ConfirmReferenceRequest']>,
  Assignable<FetchFulltextRequest, Schemas['FetchFulltextRequest']>,
  Assignable<ImportDatasetRequest, Schemas['ImportDatasetRequest']>,
  Assignable<RegisterDatasetRequest, Schemas['RegisterDatasetRequest']>,
  Assignable<UpdateDatasetRequest, Schemas['UpdateDatasetRequest']>,
  Assignable<ChartRequest, Schemas['ChartRequest']>,
  Assignable<RegisterFigureRequest, Schemas['RegisterFigureRequest']>,
  Assignable<TableRequest, Schemas['TableRequest']>,
  Assignable<ReproRequest, Schemas['ReproRequest']>,
  Assignable<RenameConversationRequest, Schemas['RenameConversationRequest']>,
  Assignable<OverrideSkillRequest, Schemas['OverrideSkillRequest']>,
  Assignable<KeepSkillRequest, Schemas['KeepSkillRequest']>,
  Assignable<ConfirmScriptsRequest, Schemas['ConfirmScriptsRequest']>,
  Assignable<MarkRunRequest, Schemas['MarkRunRequest']>,
  Assignable<ImportRunRequest, Schemas['ImportRunRequest']>,
  Assignable<ExternalReviewRequest, Schemas['ExternalReviewRequest']>,
  Assignable<SavePlanRequest, Schemas['SavePlanRequest']>,
  Assignable<LockPlanRequest, Schemas['LockPlanRequest']>,
  Assignable<MatchPlanRequest, Schemas['MatchPlanRequest']>,
  // The same bodies looked up through the operations the client calls.
  Assignable<PutDirectionRequest, JsonRequest<'/api/workspaces/{ws}/direction', 'put'>>,
  Assignable<AnswerRequest, JsonRequest<'/api/workspaces/{ws}/questions/{qid}/answer', 'post'>>,
  Assignable<StartJobRequest, JsonRequest<'/api/workspaces/{ws}/jobs', 'post'>>,
  Assignable<AppConfigPatch, JsonRequest<'/api/config', 'patch'>>,
  Assignable<ConfigPatch, JsonRequest<'/api/workspaces/{ws}/config', 'patch'>>,
  Assignable<SaveComputeBackendRequest, JsonRequest<'/api/compute/backends/{backend_id}', 'put'>>,
  Assignable<EditProviderRequest, JsonRequest<'/api/providers/{provider_id}', 'patch'>>,
  Assignable<AddProviderRequest, JsonRequest<'/api/providers', 'post'>>,
  Assignable<CreatePaperRequest, JsonRequest<'/api/workspaces/{ws}/papers', 'post'>>,
  Assignable<OutlineActionRequest, JsonRequest<'/api/workspaces/{ws}/papers/{pid}/outline', 'post'>>,
  Assignable<AcceptReviewRequest, JsonRequest<'/api/workspaces/{ws}/papers/{pid}/review/accept', 'post'>>,
  Assignable<CiteSupportPaperRequest, JsonRequest<'/api/workspaces/{ws}/papers/{pid}/cite-support', 'post'>>,
  Assignable<CacheMoveRequest, JsonRequest<'/api/workspaces/{ws}/cache/move', 'post'>>,
  Assignable<RollbackRequest, JsonRequest<'/api/workspaces/{ws}/history/{version}/rollback', 'post'>>,
  Assignable<AddReferenceRequest, JsonRequest<'/api/workspaces/{ws}/references', 'post'>>,
  Assignable<{ content_base64: string }, JsonRequest<'/api/workspaces/{ws}/references:import-preview', 'post'>>,
  Assignable<ImportReferencesRequest, JsonRequest<'/api/workspaces/{ws}/references:import', 'post'>>,
  Assignable<{ citekeys: string[] }, JsonRequest<'/api/workspaces/{ws}/references:verify', 'post'>>,
  Assignable<FetchFulltextRequest, JsonRequest<'/api/workspaces/{ws}/references/{citekey}/fulltext', 'post'>>,
  Assignable<ImportDatasetRequest, JsonRequest<'/api/workspaces/{ws}/datasets:import', 'post'>>,
  Assignable<RegisterDatasetRequest, JsonRequest<'/api/workspaces/{ws}/datasets', 'post'>>,
  Assignable<UpdateDatasetRequest, JsonRequest<'/api/workspaces/{ws}/datasets/{did}', 'patch'>>,
  Assignable<ChartRequest, JsonRequest<'/api/workspaces/{ws}/charts', 'post'>>,
  Assignable<RegisterFigureRequest, JsonRequest<'/api/workspaces/{ws}/figures/{name}/provenance', 'post'>>,
  Assignable<TableRequest, JsonRequest<'/api/workspaces/{ws}/tables', 'post'>>,
  Assignable<ReproRequest, JsonRequest<'/api/workspaces/{ws}/repro', 'post'>>,
  Assignable<MarkRunRequest, JsonRequest<'/api/workspaces/{ws}/runs/{rid}/mark', 'post'>>,
  Assignable<ImportRunRequest, JsonRequest<'/api/workspaces/{ws}/runs:import', 'post'>>,
  Assignable<ExternalReviewRequest, JsonRequest<'/api/workspaces/{ws}/papers:review-external', 'post'>>,
];

/**
 * Compile-time link between the hand-written event types (types.ts) and the payload types generated
 * from `schemas/events/*.schema.json` (events.generated.ts). When the server's event shape changes,
 * the web typecheck fails here:
 * - a typed event must still be a valid `OrangeEvent` (the envelope the SSE client parses);
 * - the generated `job.progress` payload must still match the hand-written `JobProgressEventData`
 *   the app and the mocks use.
 */
export type EventContract = [
  Assignable<TypedOrangeEvent, OrangeEvent>,
  Assignable<EventDataByType['job.progress'], JobProgressEventData>,
];
