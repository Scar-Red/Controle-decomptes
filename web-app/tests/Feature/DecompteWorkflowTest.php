<?php

use App\Models\Decompte;
use App\Models\Marche;
use App\Models\User;
use Database\Seeders\DemoSeeder;
use Illuminate\Http\Client\Request;
use Illuminate\Http\UploadedFile;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Storage;
use Illuminate\Support\Str;
use Inertia\Testing\AssertableInertia as Assert;

function controleUser(Marche $marche, string $role): User
{
    $user = User::factory()->create();
    $user->forceFill(['role' => $role])->save();
    $user->marches()->attach($marche);

    return $user;
}

/** @return array<string, string> */
function controleLine(string $quantity = '45.000'): array
{
    return [
        'code' => 'A102', 'designation' => 'Terrassement courant', 'unit' => 'm3',
        'quantity' => $quantity, 'previous_quantity' => '65.000', 'month_quantity' => '40.000',
        'cumulative_quantity' => '105.000', 'unit_price' => '250.00', 'amount' => '26250.00',
    ];
}

function controleRecord(Marche $marche, string $period, string $status, int $version = 1, string $quantity = '45.000'): Decompte
{
    return Decompte::query()->create([
        'marche_id' => $marche->id, 'marche_version_id' => $marche->versions()->firstOrFail()->id,
        'period' => $period, 'version' => $version, 'status' => $status,
        'file_name' => 'decompte.xlsx', 'file_path' => 'decomptes/'.Str::uuid().'.xlsx',
        'sha256' => str_repeat('a', 64), 'lines' => [controleLine($quantity)],
    ]);
}

beforeEach(function () {
    $this->seed(DemoSeeder::class);
    $this->marche = Marche::query()->firstWhere('reference', 'M-001');

    config(['services.document_control.url' => 'http://controle.test']);
    Http::preventStrayRequests();
    Storage::fake('local');
});

test('le tableau de bord distingue versions déposées et derniers dossiers à traiter', function () {
    config(['inertia.ssr.enabled' => false]);
    controleRecord($this->marche, '2026-01', Decompte::BLOQUE);
    controleRecord($this->marche, '2026-01', Decompte::VALIDE, version: 2);
    controleRecord($this->marche, '2026-02', Decompte::EN_ALERTE);

    $this->actingAs(controleUser($this->marche, User::DIRECTION))
        ->get(route('dashboard'))
        ->assertOk()
        ->assertInertia(fn (Assert $page) => $page->component('Dashboard')
            ->where('counts.all', 3)
            ->where('counts.pending', 1)
            ->where('counts.validated', 1));
});

test('l’import du bordereau ne modifie pas une version déjà présente', function () {
    $file = tempnam(sys_get_temp_dir(), 'bordereau');
    expect($file)->not->toBeFalse();

    try {
        $payload = [
            'reference' => 'M-001',
            'name' => 'Marché de démonstration',
            'number' => 2,
            'effective_on' => '2026-02-01',
            'lines' => [
                ['code' => ' a102 ', 'designation' => 'Terrassement', 'unit' => 'm3', 'unit_price' => '311.000123'],
            ],
        ];
        file_put_contents($file, json_encode($payload, JSON_THROW_ON_ERROR));
        $this->artisan('controle:referentiel', ['file' => $file])->assertSuccessful();

        $payload['lines'][0]['unit_price'] = '350.00';
        file_put_contents($file, json_encode($payload, JSON_THROW_ON_ERROR));
        $this->artisan('controle:referentiel', ['file' => $file])->assertFailed();

        $imported = $this->marche->versions()->where('number', 2)->firstOrFail()->lines()->firstOrFail();
        expect($imported->code)->toBe('A102')->and($imported->unit_price)->toBe('311.000123');
    } finally {
        unlink($file);
    }
});

test('le fichier original privé et les versions de dépôt sont conservés', function () {
    $user = controleUser($this->marche, User::BUREAU_ORDRE);
    $alert = ['code' => 'A102', 'rule' => 'RM-04', 'severity' => 'ALERTE', 'observed' => '65', 'expected' => '0'];
    Http::fake([
        'controle.test/extract' => Http::response(['lines' => [controleLine()], 'issues' => []]),
        'controle.test/check' => Http::response(['status' => 'ALERTE', 'anomalies' => [$alert]]),
    ]);

    $this->actingAs($user);

    foreach ([1, 2] as $version) {
        $file = UploadedFile::fake()->create('decompte.xlsx', 10, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');
        $sha = hash_file('sha256', $file->getPathname());
        $response = $this->post(route('decomptes.store'), [
            'marche_id' => $this->marche->id, 'period' => '2026-08', 'file' => $file,
        ]);
        $record = Decompte::query()->where('period', '2026-08')->where('version', $version)->firstOrFail();

        $response->assertRedirect(route('decomptes.show', $record));
        Storage::disk('local')->assertExists($record->file_path);
        expect($record->sha256)->toBe($sha)
            ->and($record->status)->toBe(Decompte::EN_ALERTE)
            ->and($record->events()->pluck('action')->all())->toBe(['DEPOT', 'EXTRACTION', 'CONTROLE']);
        $this->get(route('decomptes.original', $record))->assertDownload('decompte.xlsx');
    }
});

test('une lecture incertaine attend la revue avant le premier contrôle', function () {
    $user = controleUser($this->marche, User::DIRECTION);
    $issue = ['code' => 'A102', 'rule' => 'RM-07', 'severity' => 'REVUE'];

    Http::fake([
        'controle.test/extract' => Http::response(['lines' => [[...controleLine(), 'quantity' => null]], 'issues' => [$issue]]),
        'controle.test/check' => Http::response(['status' => 'CONFORME', 'anomalies' => []]),
    ]);

    $this->actingAs($user)->post(route('decomptes.store'), [
        'marche_id' => $this->marche->id, 'period' => '2026-08',
        'file' => UploadedFile::fake()->create('decompte.pdf', 5, 'application/pdf'),
    ])->assertRedirect();
    $record = Decompte::query()->sole();

    expect($record->status)->toBe(Decompte::A_CONTROLER)->and($record->issues)->toBe([$issue]);
    Http::assertNotSent(fn (Request $request): bool => str_ends_with($request->url(), '/check'));
    $this->post(route('decomptes.decide', $record), ['decision' => 'valider'])->assertSessionHasErrors('decision');

    $this->patch(route('decomptes.review', $record), [
        'lines' => [[...controleLine(), 'quantity' => '45,000']],
    ])->assertRedirect(route('decomptes.show', $record));

    expect($record->fresh()->lines[0]['quantity'])->toBe('45.000')
        ->and($record->fresh()->status)->toBe(Decompte::CONFORME)
        ->and($record->events()->firstWhere('action', 'REVUE_LIGNES')->details['previous_issues'])->toBe([$issue]);
});

test('la validation motivée recontrôle uniquement les quantités des versions antérieures actives', function () {
    $user = controleUser($this->marche, User::DIRECTION);
    $oldVersion = controleRecord($this->marche, '2026-07', Decompte::VALIDE, 1, '99.000');
    $oldVersion->update(['superseded_at' => now()]);
    controleRecord($this->marche, '2026-07', Decompte::VALIDE, 2, '20.000');
    controleRecord($this->marche, '2026-08', Decompte::VALIDE, 1, '50.000');
    controleRecord($this->marche, '2026-08', Decompte::REJETE, 2, '999.000');
    $record = controleRecord($this->marche, '2026-09', Decompte::EN_ALERTE);

    $alert = ['code' => 'A102', 'rule' => 'RM-04', 'severity' => 'ALERTE', 'observed' => '65', 'expected' => '70'];
    Http::fake(['controle.test/check' => Http::response(['status' => 'ALERTE', 'anomalies' => [$alert]])]);

    $this->actingAs($user)->post(route('decomptes.decide', $record), ['decision' => 'valider'])
        ->assertSessionHasErrors('decision');
    expect($record->fresh()->status)->toBe(Decompte::EN_ALERTE);

    $this->post(route('decomptes.decide', $record), ['decision' => 'valider', 'justification' => 'Alerte revue et motivée'])
        ->assertRedirect(route('decomptes.show', $record));

    Http::assertSentCount(2);
    Http::assertSent(fn (Request $request): bool => array_column($request['history'], 'quantity') === ['20.000', '50.000']);
    expect($record->fresh()->status)->toBe(Decompte::VALIDE)
        ->and($record->events()->firstWhere('action', 'VALIDATION')->actor_id)->toBe($user->id);
});

test('le recontrôle d’un prix bloquant empêche la validation', function () {
    $user = controleUser($this->marche, User::DIRECTION);
    $record = controleRecord($this->marche, '2026-09', Decompte::CONFORME);
    $error = ['code' => 'A102', 'rule' => 'RM-03', 'severity' => 'BLOCAGE', 'observed' => '275', 'expected' => '250'];
    Http::fake(['controle.test/check' => Http::response(['status' => 'BLOCAGE', 'anomalies' => [$error]])]);

    $this->actingAs($user)->post(route('decomptes.decide', $record), ['decision' => 'valider'])
        ->assertSessionHasErrors('decision');

    expect($record->fresh()->status)->toBe(Decompte::BLOQUE)->and($record->fresh()->validated_at)->toBeNull();
});

test('un bureau d’ordre ne décide pas et un utilisateur sans affectation ne télécharge pas', function () {
    $bureau = controleUser($this->marche, User::BUREAU_ORDRE);
    $outsider = User::factory()->create();
    $record = controleRecord($this->marche, '2026-09', Decompte::CONFORME);

    $this->actingAs($bureau)->post(route('decomptes.decide', $record), ['decision' => 'valider'])->assertForbidden();
    expect($record->events()->sole()->action)->toBe('DECISION_INTERDITE');
    $this->patch(route('decomptes.review', $record), ['lines' => [controleLine()]])->assertForbidden();

    $this->actingAs($outsider)->get(route('decomptes.original', $record))->assertForbidden();
    Http::assertNothingSent();
});

test('une nouvelle version validée remplace le cumul de son mois sans supprimer la précédente', function () {
    $user = controleUser($this->marche, User::DIRECTION);
    $previous = controleRecord($this->marche, '2026-09', Decompte::VALIDE);
    $record = controleRecord($this->marche, '2026-09', Decompte::CONFORME, 2);
    Http::fake(['controle.test/check' => Http::response(['status' => 'CONFORME', 'anomalies' => []])]);

    $this->actingAs($user)->post(route('decomptes.decide', $record), ['decision' => 'valider'])
        ->assertRedirect(route('decomptes.show', $record));

    expect($previous->fresh()->status)->toBe(Decompte::VALIDE)
        ->and($previous->fresh()->superseded_at)->not->toBeNull()
        ->and($record->fresh()->superseded_at)->toBeNull()
        ->and($record->fresh()->status)->toBe(Decompte::VALIDE);
});
