import type {
  CrossModalSearchRequest,
  IngestionChannel,
  MultimodalEpisode,
} from "../types/cdm";

export interface ApiEnvelope<T> {
  code: number;
  message: string;
  data: T;
  sm3TraceId: string;
}

export class GovernanceApiClient {
  constructor(private readonly baseUrl = "/api/v1", private tenantId = "HOSP_FIRST_AFFILIATED") {}

  private headers(): HeadersInit {
    return {
      "Content-Type": "application/json",
      "X-LingShu-Tenant": this.tenantId,
    };
  }

  async triggerChannelSync(connId: string, channel: IngestionChannel): Promise<ApiEnvelope<{ stagedCount: number }>> {
    const res = await fetch(`${this.baseUrl}/ingestion/sync`, {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify({ connId, channel }),
    });
    return res.json();
  }

  async fusePatientEpisodes(windowPreDays = 14, windowPostDays = 7): Promise<ApiEnvelope<MultimodalEpisode[]>> {
    const res = await fetch(`${this.baseUrl}/fusion/execute`, {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify({ windowPreDays, windowPostDays }),
    });
    return res.json();
  }

  async searchMultimodalCdr(req: CrossModalSearchRequest): Promise<ApiEnvelope<{ total: number; items: MultimodalEpisode[] }>> {
    const res = await fetch(`${this.baseUrl}/cdr/multimodal-search`, {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify(req),
    });
    return res.json();
  }
}
