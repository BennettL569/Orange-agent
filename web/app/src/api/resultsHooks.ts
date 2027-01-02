/**
 * Queries and mutations of the "Data & figures" page: the dataset registry and data manifest, the
 * figures and tables made from the ledger, and reproduction packages (docs/dev/COMPUTE.md §11–12,
 * docs/dev/WRITING.md §7). Kept apart from hooks.ts so that the page's API surface stays in one place.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type {
  ChartRequest,
  ImportDatasetRequest,
  RegisterDatasetRequest,
  RegisterFigureRequest,
  ReproRequest,
  TableRequest,
  UpdateDatasetRequest,
  WorkspaceId,
} from '@orange/sdk';
import { useClient } from '../services';
import { qk } from './keys';

// -- datasets -----------------------------------------------------------------------------------

/** Datasets with their file status, the manifest status and the runs that recorded other data. */
export const useDatasets = (ws: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.datasets(ws), queryFn: () => client.listDatasets(ws) });
};

/** After a dataset change: the registry (the server also emits `dataset.*`) and the version history. */
function useDatasetsSettled(ws: WorkspaceId) {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: qk.datasets(ws) });
    void qc.invalidateQueries({ queryKey: qk.history(ws) });
  };
}

/** Copy a file or folder of this computer into `data/` (can take long for large data). */
export const useImportDataset = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useDatasetsSettled(ws);
  return useMutation({ mutationFn: (body: ImportDatasetRequest) => client.importDataset(ws, body), onSettled: settled });
};

export const useRegisterDataset = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useDatasetsSettled(ws);
  return useMutation({ mutationFn: (body: RegisterDatasetRequest) => client.registerDataset(ws, body), onSettled: settled });
};

export const useUpdateDataset = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useDatasetsSettled(ws);
  return useMutation({
    mutationFn: (v: { id: string; body: UpdateDatasetRequest }) => client.updateDataset(ws, v.id, v.body),
    onSettled: settled,
  });
};

export const useRehashDataset = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useDatasetsSettled(ws);
  return useMutation({ mutationFn: (id: string) => client.rehashDataset(ws, id), onSettled: settled });
};

export const useRemoveDataset = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useDatasetsSettled(ws);
  return useMutation({ mutationFn: (id: string) => client.removeDataset(ws, id), onSettled: settled });
};

/** Write `data/MANIFEST.sha256` and `data/DATASHEET.md` again. */
export const useRefreshDataManifest = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useDatasetsSettled(ws);
  return useMutation({ mutationFn: () => client.refreshDataManifest(ws), onSettled: settled });
};

/** Read the data files never checked on this computer (the datasets' `unchecked` status). */
export const useCheckDataFiles = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useDatasetsSettled(ws);
  return useMutation({ mutationFn: () => client.checkDataFiles(ws), onSettled: settled });
};

// -- figures and tables ---------------------------------------------------------------------------

export const useFigures = (ws: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.figures(ws), queryFn: () => client.listFigures(ws) });
};

/** One figure with the plotted data of an Orange chart (loaded when its provenance is opened). */
export const useFigure = (ws: WorkspaceId, name: string, enabled: boolean) => {
  const client = useClient();
  return useQuery({ queryKey: qk.figure(ws, name), queryFn: () => client.getFigure(ws, name), enabled });
};

export const useTables = (ws: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.tables(ws), queryFn: () => client.listTables(ws) });
};

/** One table with its LaTeX source and CSV (loaded when it is opened). */
export const useTable = (ws: WorkspaceId, name: string, enabled: boolean) => {
  const client = useClient();
  return useQuery({ queryKey: qk.table(ws, name), queryFn: () => client.getTable(ws, name), enabled });
};

/** After a figure or table was written: the lists (and a paper's files, for a table copied into it). */
function useResultsSettled(ws: WorkspaceId) {
  const qc = useQueryClient();
  return (papers = false) => {
    void qc.invalidateQueries({ queryKey: qk.results(ws) });
    if (papers) void qc.invalidateQueries({ queryKey: qk.papers(ws) });
  };
}

/** Draw a chart from the ledger (`results/figures/<name>.pdf` + SVG preview + provenance). */
export const useCreateChart = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useResultsSettled(ws);
  return useMutation({ mutationFn: (body: ChartRequest) => client.createChart(ws, body), onSettled: () => settled() });
};

/** Draw an Orange chart again at another width; what a paper's last build says about it changes, too. */
export const useRedrawChart = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useResultsSettled(ws);
  return useMutation({
    mutationFn: (v: { name: string; width_mm?: number }) => client.redrawChart(ws, v.name, { width_mm: v.width_mm }),
    onSettled: () => settled(true),
  });
};

/** Record the provenance of an image made elsewhere. */
export const useRegisterFigure = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useResultsSettled(ws);
  return useMutation({
    mutationFn: (v: { name: string; body: RegisterFigureRequest }) => client.registerFigure(ws, v.name, v.body),
    onSettled: () => settled(true),
  });
};

/** Generate a table from the ledger (optionally copied into a paper). */
export const useCreateTable = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useResultsSettled(ws);
  return useMutation({ mutationFn: (body: TableRequest) => client.createTable(ws, body), onSettled: (_d, _e, body) => settled(Boolean(body.paper)) });
};

// -- reproduction packages ------------------------------------------------------------------------

/** Export a reproduction package (paper or runs) to the workspace's `results/repro/`. */
export const useExportRepro = (ws: WorkspaceId) => {
  const client = useClient();
  return useMutation({ mutationFn: (body: ReproRequest) => client.exportRepro(ws, body) });
};
