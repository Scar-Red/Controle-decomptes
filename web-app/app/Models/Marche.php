<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Attributes\Fillable;
use Illuminate\Database\Eloquent\Builder;
use Illuminate\Database\Eloquent\Model;
use Illuminate\Database\Eloquent\Relations\HasMany;

#[Fillable(['reference', 'name'])]
class Marche extends Model
{
    /** @return HasMany<MarcheVersion, $this> */
    public function versions(): HasMany
    {
        return $this->hasMany(MarcheVersion::class);
    }

    /** @param Builder<Marche> $query */
    public function scopeAccessibleTo(Builder $query, User $user): void
    {
        if ($user->role !== User::ADMINISTRATEUR) {
            $query->whereIn('marches.id', $user->marches()->select('marches.id'));
        }
    }

    /** @return array{id: int, reference: string, name: string} */
    public function summary(): array
    {
        return $this->only('id', 'reference', 'name');
    }
}
