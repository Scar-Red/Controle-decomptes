<?php

namespace App\Console\Commands;

use App\Models\Marche;
use App\Models\User;
use Illuminate\Console\Command;
use Illuminate\Support\Facades\DB;

class ProvisionControleUser extends Command
{
    protected $signature = 'controle:utilisateur
        {email : Adresse du compte nominatif}
        {role : bureau_ordre, direction ou administrateur}
        {--name= : Nom affiché}
        {--marche=* : Référence d’un marché accessible}
        {--replace : Autorise la mise à jour d’un compte existant}';

    protected $description = 'Crée un compte nominatif et lui attribue les marchés autorisés.';

    public function handle(): int
    {
        $email = mb_strtolower((string) $this->argument('email'));
        $role = (string) $this->argument('role');

        if (strlen($email) > 255 || ! filter_var($email, FILTER_VALIDATE_EMAIL) || ! in_array($role, [User::BUREAU_ORDRE, User::DIRECTION, User::ADMINISTRATEUR], true)) {
            $this->error('Saisissez une adresse valide et un rôle autorisé.');

            return self::INVALID;
        }

        $references = array_values(array_unique($this->option('marche')));
        $markets = Marche::query()->whereIn('reference', $references)->pluck('id');

        if ($markets->count() !== count($references)) {
            $this->error('Au moins une référence de marché est inconnue.');

            return self::INVALID;
        }

        $existingUser = User::query()->firstWhere('email', $email);

        if ($existingUser !== null && ! $this->option('replace')) {
            $this->error('Ce compte existe déjà. Utilisez --replace pour le mettre à jour.');

            return self::INVALID;
        }

        $password = getenv('CONTROLE_USER_PASSWORD');

        if ($password === false && $this->input->isInteractive()) {
            $password = $this->secret('Mot de passe (12 caractères minimum)');
        }

        if (! is_string($password) || strlen($password) < 12 || strlen($password) > 72) {
            $this->error('Fournissez un mot de passe de 12 à 72 octets.');

            return self::INVALID;
        }

        DB::transaction(function () use ($existingUser, $email, $role, $password, $references, $markets): void {
            $user = $existingUser ?? new User;
            $user->forceFill([
                'name' => $this->option('name') ?: ($existingUser->name ?? $email),
                'email' => $email,
                'password' => $password,
                'email_verified_at' => $existingUser->email_verified_at ?? now(),
                'role' => $role,
            ])->save();

            if ($references !== []) {
                $user->marches()->sync($markets);
            }
        });

        $this->info('Compte enregistré.');

        return self::SUCCESS;
    }
}
