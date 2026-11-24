<?php

namespace App\Http\Controllers;

use App\Exceptions\DocumentControlException;
use App\Http\Requests\ReviewDecompteLinesRequest;
use App\Models\Decompte;
use App\Models\DecompteEvent;
use App\Models\Marche;
use App\Models\User;
use App\Services\DecompteWorkflow;
use Illuminate\Http\RedirectResponse;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\Gate;
use Illuminate\Support\Facades\Storage;
use Illuminate\Validation\Rule;
use Illuminate\Validation\ValidationException;
use Inertia\Inertia;
use Inertia\Response;
use Symfony\Component\HttpFoundation\StreamedResponse;

class DecompteController
{
    public function __construct(private DecompteWorkflow $workflow) {}

    public function index(Request $request): Response
    {
        /** @var User $user */
        $user = $request->user();
        $filters = $request->validate([
            'marche_id' => ['nullable', 'integer'],
            'status' => ['nullable', 'string', 'max:24'],
        ]);
        $decomptes = Decompte::query()->accessibleTo($user)->with('marche');

        if (isset($filters['marche_id'])) {
            $decomptes->where('marche_id', $filters['marche_id']);
        }

        if (isset($filters['status'])) {
            $decomptes->where('status', $filters['status']);
        }

        return Inertia::render('Decomptes/Index', [
            'decomptes' => $decomptes->latest('id')->paginate(20)->withQueryString()->through(fn (Decompte $decompte) => $decompte->summary()),
            'marches' => Marche::query()->accessibleTo($user)->orderBy('reference')->get()->map->summary(),
            'canDeposit' => $user->canDepositDecompte(),
            'filters' => $filters,
        ]);
    }

    public function store(Request $request): RedirectResponse
    {
        /** @var User $user */
        $user = $request->user();
        abort_unless($user->canDepositDecompte(), 403);

        $input = $request->validate([
            'marche_id' => ['required', 'integer'],
            'period' => ['required', 'date_format:Y-m', 'regex:/^[1-9]\d{3}-(0[1-9]|1[0-2])$/D'],
            'file' => ['required', 'file', 'extensions:pdf,xlsx', 'mimes:pdf,xlsx', 'max:20480'],
        ]);
        $marche = Marche::query()->accessibleTo($user)->findOrFail($request->integer('marche_id'));
        $decompte = $this->workflow->deposit($user, $marche, $input['period'], $input['file']);
        $this->flash('Le décompte a été déposé.');

        return to_route('decomptes.show', $decompte);
    }

    public function show(Decompte $decompte): Response
    {
        Gate::authorize('view', $decompte);
        $decompte->load(['marche', 'marcheVersion']);
        $editable = $this->workflow->canEdit($decompte);
        $canEdit = $editable && Gate::allows('update', $decompte);
        /** @var User $user */
        $user = request()->user();

        return Inertia::render('Decomptes/Show', [
            'decompte' => [
                ...$decompte->summary(),
                'marche_version' => [
                    ...$decompte->marcheVersion->only('id', 'number'),
                    'effective_on' => $decompte->marcheVersion->effective_on->toDateString(),
                ],
                'sha256' => $decompte->sha256,
                'validated_at' => $decompte->validated_at?->toISOString(),
                'superseded_at' => $decompte->superseded_at?->toISOString(),
                'lines' => $decompte->lines ?? [],
                'issues' => $decompte->issues ?? [],
                'anomalies' => $decompte->anomalies ?? [],
                'events' => $decompte->events()->orderByDesc('id')->get()->map(fn (DecompteEvent $event) => [
                    'id' => $event->id,
                    'action' => $event->action,
                    'actor' => $event->actor_name,
                    'created_at' => $event->created_at->toISOString(),
                    'justification' => $event->justification,
                ]),
                'versions' => $decompte->periodVersions()->orderByDesc('version')->get(['id', 'version', 'status']),
            ],
            'canDeposit' => $user->canDepositDecompte(),
            'canEdit' => $canEdit,
            'canDecide' => $editable && Gate::allows('decide', $decompte),
            'canRetry' => $editable
                && in_array($decompte->status, [Decompte::A_CONTROLER, Decompte::EXTRACTION_ECHOUEE], true)
                && Gate::allows('retry', $decompte),
        ]);
    }

    public function original(Decompte $decompte): StreamedResponse
    {
        Gate::authorize('view', $decompte);
        $disk = Storage::disk('local');
        abort_unless($disk->exists($decompte->file_path), 404);

        return $disk->download($decompte->file_path, $decompte->file_name, [
            'Cache-Control' => 'private, no-store',
            'X-Content-Type-Options' => 'nosniff',
        ]);
    }

    public function extract(Request $request, Decompte $decompte): RedirectResponse
    {
        Gate::authorize('retry', $decompte);
        /** @var User $user */
        $user = $request->user();
        $this->workflow->restart($decompte, $user);
        $this->flash('L’extraction a été relancée.');

        return to_route('decomptes.show', $decompte);
    }

    public function review(ReviewDecompteLinesRequest $request, Decompte $decompte): RedirectResponse
    {
        /** @var User $user */
        $user = $request->user();

        try {
            $this->workflow->correctLines($decompte, $user, $request->validated('lines'));
        } catch (DocumentControlException $error) {
            throw ValidationException::withMessages(['lines' => $error->getMessage()]);
        }

        $this->flash('Les lignes ont été enregistrées et contrôlées.');

        return to_route('decomptes.show', $decompte);
    }

    public function decide(Request $request, Decompte $decompte): RedirectResponse
    {
        /** @var User $user */
        $user = $request->user();

        if (Gate::denies('decide', $decompte) && Gate::allows('view', $decompte)) {
            $this->workflow->recordDeniedDecision($decompte, $user);
        }

        Gate::authorize('decide', $decompte);
        $input = $request->validate([
            'decision' => ['required', Rule::in(['valider', 'rejeter', 'corriger'])],
            'justification' => ['required_if:decision,rejeter,corriger', 'nullable', 'string', 'max:2000'],
        ]);

        try {
            $this->workflow->decide($decompte, $user, $input['decision'], $input['justification'] ?? null);
        } catch (DocumentControlException $error) {
            throw ValidationException::withMessages(['decision' => $error->getMessage()]);
        }

        $this->flash('La décision a été enregistrée.');

        return to_route('decomptes.show', $decompte);
    }

    private function flash(string $message): void
    {
        Inertia::flash('toast', ['type' => 'success', 'message' => $message]);
    }
}
