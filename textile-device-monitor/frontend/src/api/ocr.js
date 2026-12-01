import api from './client';

let owner;
function browserID() {
  if (owner) return owner;
  const key = 'ocr-browser-id';
  try {
    owner = localStorage.getItem(key);
  } catch {
    /* Ephemeral browser. */
  }
  if (!owner) {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    owner = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    try {
      localStorage.setItem(key, owner);
    } catch {
      /* Keep the session ID in memory. */
    }
  }
  return owner;
}
function config(options = {}) {
  return { ...options, headers: { 'X-OCR-Browser-ID': browserID(), ...options.headers } };
}
const job = (id) => `/ocr/jobs/${encodeURIComponent(id)}`;
const batch = (id) => `/ocr/batches/${encodeURIComponent(id)}`;
const page = (id, number) => `${job(id)}/pages/${number}`;
const upload = () => config({ timeout: 600000, headers: { 'Content-Type': 'multipart/form-data' } });
export const ocrApi = {
  getStatus: () => api.get('/ocr/status', config()),
  createJob: (data) => api.post('/ocr/jobs', data, upload()),
  createBatchJobs: (data) => api.post('/ocr/jobs/batch', data, upload()),
  listBatches: () => api.get('/ocr/batches', config()),
  getBatch: (id) => api.get(batch(id), config()),
  deleteBatch: (id) => api.delete(batch(id), config()),
  getJob: (id) => api.get(job(id), config()),
  retry: (id) => api.post(`${job(id)}/retry`, {}, config()),
  getJobResult: (id, original = false) =>
    api.get(`${job(id)}/result`, config({ params: original ? { view: 'original' } : {} })),
  pageImage: (id, number, view, signal) =>
    api.get(`${page(id, number)}/image`, config({ params: { view }, responseType: 'blob', signal })),
  savePage: (id, number, changes) => api.put(page(id, number), changes, config()),
  saveStructure: (id, body) => api.put(`${job(id)}/structure`, body, config()),
  recognizeRegion: (id, number, body) =>
    api.post(`${page(id, number)}/recognize-region`, body, config({ timeout: 600000 })),
  export: (kind, body) =>
    api.post(`/ocr/jobs/export/${kind}`, body, config({ responseType: 'blob', timeout: 600000 })),
  exportBatchDocx: (ids) => ocrApi.export('docx', { job_ids: ids }),
  downloadArtifact: (id, kind) =>
    api.get(`${job(id)}/artifacts/${kind}`, config({ responseType: 'blob' })),
};
