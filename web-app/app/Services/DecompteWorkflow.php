<?php

namespace App\Services;

use App\Jobs\ExtractDecompte;
use App\Models\Decompte;
use App\Models\Marche;
use App\Models\User;
use Illuminate\Http\UploadedFile;
use Illuminate\Support\Facades\Bus;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Storage;
use Illuminate\Support\Str;
use Illuminate\Validation\ValidationException;
use Throwable;

class DecompteWorkflow
{
    public function __construct(private DocumentControl $control) {}

    public function deposit(User $user, Marche $marche, string $period, UploadedFile $file): Decompte
    {
        $extension = strtolower($file->getClientOriginalExtension());
        $name = basename(str_replace('\\', '/', $file->getClientOriginalName()));
        $name = Str::limit(str_replace('%', '_', $name), 180, '');
        $sha256 = hash_file('sha256', $file->getPathname());
        $path = $file->storeAs('decomptes', Str::uuid().'.'.$extension, 'local');

        if ($sha256 === false || $path === false) {
            if ($path !== false) {
                Storage::disk('local')->delete($path);
            }

            throw ValidationException::withMessages(['file' => 'Le fichier n’a pas pu être conservé.']);
        }

        try {
            $decompte = DB::transaction(function () use ($user, $marche, $period, $name, $sha256, $path): Decompte {
                $this->lockMarket($marche->id);

                $marketVersion = $marche->versions()
                    ->whereDate('effective_on', '<=', $period.'-01')
                    ->orderByDesc('effective_on')
                    ->orderByDesc('number')
                    ->first();

                if ($marketVersion === null) {
                    throw ValidationException::withMessages(['period' => 'Aucun bordereau ne s’applique au début de cette période.']);
                }

                $priorVersion = Decompte::query()->where('marche_id', $marche->id)->where('period', $period)->max('version');

                $record = Decompte::query()->create([
                    'marche_id' => $marche->id,
                    'marche_version_id' => $marketVersion->id,
                    'period' => $period,
                    'version' => (int) $priorVersion + 1,
                    'status' => Decompte::EXTRACTION_EN_COURS,
                    'extraction_attempt' => 1,
                    'file_name' => $name,
                    'file_path' => $path,
                    'sha256' => $sha256,
                ]);

                $this->event($record, 'DEPOT', $user, details: [
                    'sha256' => $sha256,
                    'marche_version_id' => $marketVersion->id,
                ]);

                return $record;
            }, attempts: 3);
        } catch (Throwable $error) {
            Storage::disk('local')->delete($path);

            throw $error;
        }

        $this->dispatchExtraction($decompte);

        return $decompte;
    }

    public function restart(Decompte $decompte, User $user): void
    {
        $record = DB::transaction(function () use ($decompte, $user): Decompte {
            $record = $this->lockRecord($decompte);
            $this->assertEditable($record);

            if (! in_array($record->status, [Decompte::A_CONTROLER, Decompte::EXTRACTION_ECHOUEE], true)) {
                throw ValidationException::withMessages(['file' => 'Cette version n’attend pas une nouvelle extraction.']);
            }

            $record->update([
                'status' => Decompte::EXTRACTION_EN_COURS,
                'extraction_attempt' => $record->extraction_attempt + 1,
            ]);
            $this->event($record, 'RELANCE_EXTRACTION', $user);

            return $record;
        }, attempts: 3);

        $this->dispatchExtraction($record);
    }

    /** @param array{lines: list<array<string, mixed>>, issues: list<array<string, mixed>>} $extraction */
    public function storeExtraction(Decompte $decompte, int $attempt, array $extraction): void
    {
        DB::transaction(function () use ($decompte, $attempt, $extraction): void {
            $record = $this->lockRecord($decompte);

            if (! $this->isExtractionAttempt($record, $attempt)) {
                return;
            }

            $record->fill([
                'lines' => $extraction['lines'],
                'issues' => $extraction['issues'],
                'anomalies' => [],
                'status' => Decompte::A_CONTROLER,
            ]);

            $this->event($record, 'EXTRACTION', details: [
                'lines' => $extraction['lines'],
                'issues' => $extraction['issues'],
            ]);

            if ($extraction['lines'] !== [] && $extraction['issues'] === []) {
                $this->runChecks($record);
            }

            $record->save();
        }, attempts: 3);
    }

    public function extractionFailed(int $decompteId, int $attempt): void
    {
        DB::transaction(function () use ($decompteId, $attempt): void {
            $record = $this->lockRecord(Decompte::query()->findOrFail($decompteId));

            if (! $this->isExtractionAttempt($record, $attempt)) {
                return;
            }

            $record->update(['status' => Decompte::EXTRACTION_ECHOUEE]);
            $this->event($record, 'ECHEC_EXTRACTION');
        }, attempts: 3);
    }

    /** @param list<array<string, mixed>> $lines */
    public function correctLines(Decompte $decompte, User $user, array $lines): void
    {
        DB::transaction(function () use ($decompte, $user, $lines): void {
            $record = $this->lockRecord($decompte);
            $this->assertEditable($record);

            $this->event($record, 'REVUE_LIGNES', $user, details: [
                'previous_lines' => $record->lines,
                'previous_issues' => $record->issues,
                'reviewed_lines' => $lines,
            ]);
            $record->fill(['lines' => $lines, 'issues' => []]);
            $this->runChecks($record, $user);
            $record->save();
        }, attempts: 3);
    }

    public function decide(Decompte $decompte, User $user, string $decision, ?string $justification): void
    {
        $error = DB::transaction(function () use ($decompte, $user, $decision, $justification): ?string {
            $record = $this->lockRecord($decompte);
            $this->assertEditable($record);

            if ($decision !== 'valider') {
                $record->update([
                    'status' => $decision === 'rejeter' ? Decompte::REJETE : Decompte::A_CORRIGER,
                ]);
                $this->event($record, $decision === 'rejeter' ? 'REJET' : 'DEMANDE_CORRECTION', $user, $justification);

                return null;
            }

            if (! in_array($record->status, [Decompte::CONFORME, Decompte::EN_ALERTE], true)) {
                return 'Le décompte doit être contrôlé et les erreurs bloquantes corrigées avant validation.';
            }

            if ($record->effectiveHistory()->where('period', '>', $record->period)->exists()) {
                return 'Une période ultérieure est déjà validée. Cette validation modifierait son historique de référence.';
            }

            $this->runChecks($record, $user);
            $record->save();

            if (! in_array($record->status, [Decompte::CONFORME, Decompte::EN_ALERTE], true)) {
                return 'Le recontrôle a détecté un écart à corriger avant validation.';
            }

            if ($record->status === Decompte::EN_ALERTE && blank($justification)) {
                return 'L’alerte sur l’historique exige une justification.';
            }

            $record->effectiveHistory()->where('period', $record->period)->update(['superseded_at' => now()]);
            $record->update(['status' => Decompte::VALIDE, 'validated_at' => now()]);
            $this->event($record, 'VALIDATION', $user, $justification);

            return null;
        }, attempts: 3);

        if ($error !== null) {
            throw ValidationException::withMessages(['decision' => $error]);
        }
    }

    public function canEdit(Decompte $decompte): bool
    {
        return ! in_array($decompte->status, [Decompte::VALIDE, Decompte::REJETE, Decompte::EXTRACTION_EN_COURS], true)
            && ! $decompte->periodVersions()->where('version', '>', $decompte->version)->exists();
    }

    public function recordDeniedDecision(Decompte $decompte, User $user): void
    {
        $this->event($decompte, 'DECISION_INTERDITE', $user);
    }

    private function assertEditable(Decompte $decompte): void
    {
        if (! $this->canEdit($decompte)) {
            throw ValidationException::withMessages(['decision' => 'Cette version ne peut plus être modifiée.']);
        }
    }

    private function dispatchExtraction(Decompte $decompte): void
    {
        try {
            Bus::dispatch(new ExtractDecompte($decompte->id, $decompte->extraction_attempt));
        } catch (Throwable) {
            $this->extractionFailed($decompte->id, $decompte->extraction_attempt);
        }
    }

    private function isExtractionAttempt(Decompte $record, int $attempt): bool
    {
        return $record->status === Decompte::EXTRACTION_EN_COURS && $record->extraction_attempt === $attempt;
    }

    private function lockMarket(int $id): void
    {
        Marche::query()->whereKey($id)->lockForUpdate()->firstOrFail();
    }

    private function lockRecord(Decompte $decompte): Decompte
    {
        $this->lockMarket($decompte->marche_id);

        return Decompte::query()->findOrFail($decompte->id);
    }

    private function runChecks(Decompte $decompte, ?User $user = null): void
    {
        $anomalies = $this->control->check($decompte);
        $severities = array_column($anomalies, 'severity');
        $decompte->fill([
            'anomalies' => $anomalies,
            'status' => match (true) {
                in_array('BLOCAGE', $severities, true) => Decompte::BLOQUE,
                in_array('REVUE', $severities, true) => Decompte::A_CONTROLER,
                in_array('ERREUR', $severities, true), in_array('ECART', $severities, true) => Decompte::A_CORRIGER,
                in_array('ALERTE', $severities, true) => Decompte::EN_ALERTE,
                default => Decompte::CONFORME,
            },
        ]);

        $this->event($decompte, 'CONTROLE', $user, details: [
            'marche_version_id' => $decompte->marche_version_id,
            'status' => $decompte->status,
            'anomalies' => $anomalies,
        ]);
    }

    /** @param array<string, mixed>|null $details */
    private function event(Decompte $decompte, string $action, ?User $user = null, ?string $justification = null, ?array $details = null): void
    {
        $decompte->events()->create([
            'actor_id' => $user?->id,
            'actor_name' => $user?->name,
            'action' => $action,
            'justification' => $justification,
            'details' => $details,
            'created_at' => now(),
        ]);
    }
}
