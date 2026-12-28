<?php

declare(strict_types=1);

namespace OCA\CalendarNotifier\Controller;

use OCA\CalendarNotifier\AppInfo\Application;
use OCP\AppFramework\Controller;
use OCP\AppFramework\Http;
use OCP\AppFramework\Http\Attribute\NoAdminRequired;
use OCP\AppFramework\Http\JSONResponse;
use OCP\IDBConnection;
use OCP\IRequest;
use OCP\IUserSession;
use OCP\Server;

class SyncController extends Controller {
	private const VDIRSYNCER_SYNC_URL = 'http://nextcloud-vdirsyncer:8099/sync';

	public function __construct(
		IRequest $request,
		private IDBConnection $db,
		private IUserSession $userSession,
	) {
		parent::__construct(Application::APP_ID, $request);
	}

	#[NoAdminRequired]
	public function trigger(): JSONResponse {
		$t0 = microtime(true);
		$vdir = $this->triggerVdirsyncer();
		$subs = $this->refreshUserSubscriptions();
		$duration = round(microtime(true) - $t0, 2);

		$ok = ($vdir['ok'] ?? false) === true;
		return new JSONResponse(
			[
				'ok' => $ok,
				'duration_s' => $duration,
				'vdirsyncer' => $vdir,
				'subscriptions' => $subs,
			],
			$ok ? Http::STATUS_OK : Http::STATUS_BAD_GATEWAY
		);
	}

	/**
	 * Call the internal Docker sidecar directly via cURL (bypasses Nextcloud's
	 * external-URL SSRF guard which rejects private Docker bridge addresses).
	 *
	 * @return array<string, mixed>
	 */
	private function triggerVdirsyncer(): array {
		$ch = curl_init(self::VDIRSYNCER_SYNC_URL);
		if ($ch === false) {
			return ['ok' => false, 'error' => 'curl_init failed'];
		}
		curl_setopt_array($ch, [
			CURLOPT_POST => true,
			CURLOPT_POSTFIELDS => '',
			CURLOPT_RETURNTRANSFER => true,
			CURLOPT_CONNECTTIMEOUT => 5,
			CURLOPT_TIMEOUT => 90,
		]);
		$raw = curl_exec($ch);
		$err = curl_error($ch);
		$status = (int)curl_getinfo($ch, CURLINFO_HTTP_CODE);
		curl_close($ch);

		if ($raw === false) {
			return ['ok' => false, 'error' => $err ?: 'curl_exec failed'];
		}
		$decoded = json_decode((string)$raw, true);
		if (is_array($decoded)) {
			return $decoded;
		}
		return ['ok' => $status >= 200 && $status < 300, 'http_status' => $status];
	}

	/**
	 * Refresh all subscribed ICS calendars owned by the current user.
	 *
	 * @return array{refreshed: int, errors: list<string>}
	 */
	private function refreshUserSubscriptions(): array {
		$user = $this->userSession->getUser();
		if ($user === null) {
			return ['refreshed' => 0, 'errors' => []];
		}
		$principalUri = 'principals/users/' . $user->getUID();
		$refreshed = 0;
		$errors = [];

		try {
			$serviceClass = 'OCA\\DAV\\CalDAV\\WebcalCaching\\RefreshWebcalService';
			if (!class_exists($serviceClass)) {
				return ['refreshed' => 0, 'errors' => []];
			}
			$refreshService = Server::get($serviceClass);

			$qb = $this->db->getQueryBuilder();
			$qb->select('uri', 'displayname')
				->from('calendarsubscriptions')
				->where($qb->expr()->eq('principaluri', $qb->createNamedParameter($principalUri)));
			$res = $qb->executeQuery();
			while ($row = $res->fetch()) {
				$uri = (string)($row['uri'] ?? '');
				if ($uri === '') {
					continue;
				}
				try {
					$refreshService->refreshSubscription($principalUri, $uri);
					$refreshed++;
				} catch (\Throwable $e) {
					$errors[] = $uri . ': ' . $e->getMessage();
				}
			}
			$res->closeCursor();
		} catch (\Throwable $e) {
			$errors[] = $e->getMessage();
		}

		return ['refreshed' => $refreshed, 'errors' => $errors];
	}
}
