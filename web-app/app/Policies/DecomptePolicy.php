<?php

namespace App\Policies;

use App\Models\Decompte;
use App\Models\Marche;
use App\Models\User;

class DecomptePolicy
{
    public function view(User $user, Decompte $decompte): bool
    {
        return Marche::query()->accessibleTo($user)->whereKey($decompte->marche_id)->exists();
    }

    public function update(User $user, Decompte $decompte): bool
    {
        return $user->role === User::DIRECTION && $this->view($user, $decompte);
    }

    public function retry(User $user, Decompte $decompte): bool
    {
        return $user->canDepositDecompte() && $this->view($user, $decompte);
    }

    public function decide(User $user, Decompte $decompte): bool
    {
        return $this->update($user, $decompte);
    }
}
