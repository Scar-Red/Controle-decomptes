<?php

namespace App\Jobs;

use App\Models\Decompte;
use App\Services\DecompteWorkflow;
use App\Services\DocumentControl;
use Illuminate\Contracts\Queue\ShouldQueue;
use Illuminate\Foundation\Queue\Queueable;

class ExtractDecompte implements ShouldQueue
{
    use Queueable;

    public int $tries = 1;

    public int $timeout = 300;

    public function __construct(public int $decompteId, public int $attempt) {}

    public function handle(DocumentControl $control, DecompteWorkflow $workflow): void
    {
        $decompte = Decompte::query()->findOrFail($this->decompteId);

        if ($decompte->status !== Decompte::EXTRACTION_EN_COURS || $decompte->extraction_attempt !== $this->attempt) {
            return;
        }

        $workflow->storeExtraction($decompte, $this->attempt, $control->extract($decompte));
    }

    public function failed(): void
    {
        app(DecompteWorkflow::class)->extractionFailed($this->decompteId, $this->attempt);
    }
}
