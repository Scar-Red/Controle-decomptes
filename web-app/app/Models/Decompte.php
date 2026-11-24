<?php

namespace App\Models;

use Carbon\CarbonImmutable;
use Illuminate\Database\Eloquent\Attributes\Fillable;
use Illuminate\Database\Eloquent\Builder;
use Illuminate\Database\Eloquent\Model;
use Illuminate\Database\Eloquent\Relations\BelongsTo;
use Illuminate\Database\Eloquent\Relations\HasMany;

/**
 * @property list<array<string, mixed>>|null $lines
 * @property CarbonImmutable|null $validated_at
 * @property CarbonImmutable|null $superseded_at
 */
#[Fillable(['marche_id', 'marche_version_id', 'period', 'version', 'status', 'extraction_attempt', 'file_name', 'file_path', 'sha256', 'lines', 'issues', 'anomalies', 'validated_at', 'superseded_at'])]
class Decompte extends Model
{
    public const EXTRACTION_EN_COURS = 'EXTRACTION_EN_COURS';

    public const EXTRACTION_ECHOUEE = 'EXTRACTION_ECHOUEE';

    public const A_CONTROLER = 'A_CONTROLER';

    public const A_CORRIGER = 'A_CORRIGER';

    public const BLOQUE = 'BLOQUE';

    public const EN_ALERTE = 'EN_ALERTE';

    public const CONFORME = 'CONFORME';

    public const VALIDE = 'VALIDE';

    public const REJETE = 'REJETE';

    protected function casts(): array
    {
        return [
            'version' => 'integer',
            'extraction_attempt' => 'integer',
            'lines' => 'array',
            'issues' => 'array',
            'anomalies' => 'array',
            'validated_at' => 'immutable_datetime',
            'superseded_at' => 'immutable_datetime',
        ];
    }

    /** @return BelongsTo<Marche, $this> */
    public function marche(): BelongsTo
    {
        return $this->belongsTo(Marche::class);
    }

    /** @return BelongsTo<MarcheVersion, $this> */
    public function marcheVersion(): BelongsTo
    {
        return $this->belongsTo(MarcheVersion::class);
    }

    /** @return HasMany<DecompteEvent, $this> */
    public function events(): HasMany
    {
        return $this->hasMany(DecompteEvent::class);
    }

    /** @param Builder<Decompte> $query */
    public function scopeAccessibleTo(Builder $query, User $user): void
    {
        $query->whereHas('marche', fn (Builder $marche) => $marche->accessibleTo($user));
    }

    /** @return Builder<Decompte> */
    public function periodVersions(): Builder
    {
        return self::query()->where('marche_id', $this->marche_id)->where('period', $this->period);
    }

    /** @return Builder<Decompte> */
    public function effectiveHistory(): Builder
    {
        return self::query()
            ->where('marche_id', $this->marche_id)
            ->where('status', self::VALIDE)
            ->whereNull('superseded_at');
    }

    /** @return array<string, mixed> */
    public function summary(): array
    {
        return [
            ...$this->only('id', 'period', 'version', 'status', 'file_name', 'created_at'),
            'marche' => $this->marche->summary(),
        ];
    }
}
