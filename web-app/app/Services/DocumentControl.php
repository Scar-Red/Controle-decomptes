<?php

namespace App\Services;

use App\Exceptions\DocumentControlException;
use App\Models\Decompte;
use App\Models\MarcheLine;
use Illuminate\Http\Client\ConnectionException;
use Illuminate\Http\Client\PendingRequest;
use Illuminate\Http\Client\Response;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Storage;

class DocumentControl
{
    /** @return array{lines: list<array<string, mixed>>, issues: list<array<string, mixed>>} */
    public function extract(Decompte $decompte): array
    {
        $file = Storage::disk('local')->readStream($decompte->file_path);

        if (! is_resource($file)) {
            throw new DocumentControlException('Le document original est introuvable.');
        }

        try {
            $response = $this->client()
                ->timeout((int) config('services.document_control.extraction_timeout'))
                ->attach('file', $file, $decompte->file_name)
                ->post('/extract');

            return [
                'lines' => $this->collection($response, 'lines'),
                'issues' => $this->collection($response, 'issues'),
            ];
        } catch (ConnectionException) {
            throw new DocumentControlException('Le service de contrôle est indisponible.');
        } finally {
            if (is_resource($file)) {
                fclose($file);
            }
        }
    }

    /** @return list<array<string, mixed>> */
    public function check(Decompte $decompte): array
    {
        $contract = $decompte->marcheVersion()->firstOrFail()->lines()
            ->orderBy('id')
            ->get(['code', 'unit', 'unit_price'])
            ->map(fn (MarcheLine $line) => $line->only('code', 'unit', 'unit_price'))
            ->all();

        $history = [];

        foreach ($decompte->effectiveHistory()->where('period', '<', $decompte->period)->orderBy('period')->get() as $record) {
            foreach ($record->lines ?? [] as $line) {
                $history[] = [
                    'code' => $line['code'],
                    'quantity' => $line['quantity'],
                    'source' => "Décompte #{$record->id} · {$record->period} · v{$record->version}",
                ];
            }
        }

        try {
            $response = $this->client()->timeout(15)->post('/check', [
                'lines' => $decompte->lines,
                'contract' => $contract,
                'history' => $history,
            ]);

            $anomalies = $this->collection($response, 'anomalies');

            foreach ($anomalies as $anomaly) {
                if (! in_array($anomaly['severity'] ?? null, ['ERREUR', 'BLOCAGE', 'ALERTE', 'ECART', 'REVUE'], true)) {
                    throw new DocumentControlException('Le service de contrôle a renvoyé une sévérité inconnue.');
                }
            }

            if ($anomalies === [] && $response->json('status') !== 'CONFORME') {
                throw new DocumentControlException('Le service de contrôle n’a pas confirmé le résultat.');
            }

            return $anomalies;
        } catch (ConnectionException) {
            throw new DocumentControlException('Le service de contrôle est indisponible.');
        }
    }

    private function client(): PendingRequest
    {
        return Http::baseUrl(rtrim((string) config('services.document_control.url'), '/'))
            ->connectTimeout(5)
            ->acceptJson();
    }

    /** @return list<array<string, mixed>> */
    private function collection(Response $response, string $key): array
    {
        $items = $response->json($key);

        if (! $response->successful() || ! is_array($items) || ! array_is_list($items)) {
            throw new DocumentControlException('Le service de contrôle n’a pas pu traiter le document.');
        }

        foreach ($items as $item) {
            if (! is_array($item)) {
                throw new DocumentControlException('Le service de contrôle a renvoyé des données illisibles.');
            }
        }

        return $items;
    }
}
