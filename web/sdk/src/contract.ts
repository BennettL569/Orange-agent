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
import type {
  AddPointRequest,
  AddProviderRequest,
  AnswerRequest,
  AppConfigPatch,
  ConfigPatch,
  OpenWorkspaceRequest,
  PackRequest,
  PointActionRequest,
  PutDirectionRequest,
  PutRoutingRequest,
  SaveApiRequest,
  SaveComputeBackendRequest,
  SelectSubDirectionsRequest,
  SetProviderKeyRequest,
  StartJobRequest,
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
  Assignable<PointActionRequest, Schemas['PointActionRequest']>,
  Assignable<{ ids: string[] }, Schemas['BatchVerifyRequest']>,
  Assignable<AnswerRequest, Schemas['AnswerRequest']>,
  Assignable<PutDirectionRequest, Schemas['PutDirectionRequest']>,
  Assignable<SelectSubDirectionsRequest, Schemas['SelectSubdirectionsRequest']>,
  Assignable<StartJobRequest, Schemas['StartJobRequest']>,
  Assignable<PutRoutingRequest, Schemas['PutRoutingRequest']>,
  Assignable<AddProviderRequest, Schemas['AddProviderRequest']>,
  Assignable<SetProviderKeyRequest, Schemas['SetKeyRequest']>,
  Assignable<SaveApiRequest, Schemas['SaveApiRequest']>,
  Assignable<SaveComputeBackendRequest, Schemas['SaveBackendRequest']>,
  Assignable<{ self_hosted: boolean }, Schemas['SelfHostedRequest']>,
  Assignable<PackRequest, Schemas['PackRequest']>,
  // The same bodies looked up through the operations the client calls.
  Assignable<PutDirectionRequest, JsonRequest<'/api/workspaces/{ws}/direction', 'put'>>,
  Assignable<AnswerRequest, JsonRequest<'/api/workspaces/{ws}/questions/{qid}/answer', 'post'>>,
  Assignable<StartJobRequest, JsonRequest<'/api/workspaces/{ws}/jobs', 'post'>>,
  Assignable<AppConfigPatch, JsonRequest<'/api/config', 'patch'>>,
  Assignable<ConfigPatch, JsonRequest<'/api/workspaces/{ws}/config', 'patch'>>,
  Assignable<SaveComputeBackendRequest, JsonRequest<'/api/compute/backends/{backend_id}', 'put'>>,
];
