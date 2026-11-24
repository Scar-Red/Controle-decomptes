<?php

namespace App\Models;

use Carbon\CarbonImmutable;
use Illuminate\Database\Eloquent\Attributes\Fillable;
use Illuminate\Database\Eloquent\Model;
use Illuminate\Database\Eloquent\Relations\HasMany;

/** @property CarbonImmutable $effective_on */
#[Fillable(['number', 'effective_on'])]
class MarcheVersion extends Model
{
    protected function casts(): array
    {
        return [
            'number' => 'integer',
            'effective_on' => 'immutable_date:Y-m-d',
        ];
    }

    /** @return HasMany<MarcheLine, $this> */
    public function lines(): HasMany
    {
        return $this->hasMany(MarcheLine::class);
    }
}
