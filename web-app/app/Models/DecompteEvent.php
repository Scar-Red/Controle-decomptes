<?php

namespace App\Models;

use Carbon\CarbonImmutable;
use Illuminate\Database\Eloquent\Attributes\Fillable;
use Illuminate\Database\Eloquent\Model;

/** @property CarbonImmutable $created_at */
#[Fillable(['actor_id', 'actor_name', 'action', 'justification', 'details', 'created_at'])]
class DecompteEvent extends Model
{
    public $timestamps = false;

    protected function casts(): array
    {
        return ['details' => 'array', 'created_at' => 'immutable_datetime'];
    }
}
