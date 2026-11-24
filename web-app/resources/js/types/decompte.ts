export type Marche = {
    id: number;
    reference: string;
    name: string;
};

export type BordereauVersion = {
    id: number;
    number: number;
    effective_on: string;
};

export type BordereauLine = {
    code: string;
    designation: string;
    unit: string;
    unit_price: string;
};

export type DecompteStatus =
    | 'RECU'
    | 'EXTRACTION_EN_COURS'
    | 'EXTRACTION_ECHOUEE'
    | 'A_CONTROLER'
    | 'A_CORRIGER'
    | 'BLOQUE'
    | 'EN_ALERTE'
    | 'CONFORME'
    | 'VALIDE'
    | 'REJETE';

export type DecompteSummary = {
    id: number;
    marche: Marche;
    period: string;
    version: number;
    status: DecompteStatus;
    file_name: string;
    created_at: string;
};

export type DecompteLine = {
    code: string | null;
    designation: string | null;
    unit: string | null;
    quantity: string | null;
    previous_quantity: string | null;
    month_quantity: string | null;
    cumulative_quantity: string | null;
    unit_price: string | null;
    amount: string | null;
};

export type Evidence = {
    line?: number;
    page?: number;
    row?: number;
    worksheet?: string;
    difference?: string;
    fields?: string[];
    history?: Array<{ source: string; quantity: string }>;
    [key: string]: unknown;
};

export type Anomaly = {
    code: string | null;
    rule: string;
    severity: string;
    observed: string | null;
    expected: string | null;
    message: string;
    evidence?: Evidence | null;
};

export type ExtractionIssue = {
    code?: string | null;
    message?: string;
    severity?: string;
    rule?: string;
    evidence?: Evidence | null;
};

export type AuditEvent = {
    id: number;
    action: string;
    actor: string | null;
    created_at: string;
    justification: string | null;
};

export type DecompteDetail = DecompteSummary & {
    sha256: string;
    marche_version: BordereauVersion | null;
    lines: DecompteLine[];
    issues: ExtractionIssue[];
    anomalies: Anomaly[];
    events: AuditEvent[];
    versions: Array<Pick<DecompteSummary, 'id' | 'version' | 'status'>>;
    validated_at: string | null;
    superseded_at: string | null;
};
