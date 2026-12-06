# tailscale.fish — ts_serve: run a command behind a `tailscale serve` mapping
# that lives exactly as long as its target.
command -q tailscale; or return 0

function ts_host --description "This node's tailnet DNS name"
    tailscale status --json | jq -r '.Self.DNSName' | string trim -c .
end

# shortcut: keyed on the path only, not the port, so a path mapped on another port
# also counts as taken; upgrade if -p ever carries more than one live mapping.
function ts_mapped_target --description "The target currently mapped for PATH, or empty"
    tailscale serve status --json | jq -r --arg p $argv[1] \
        '.Web // {} | to_entries[] | .value.Handlers // {} | .[$p] // empty | .Proxy // .Text // "handler"'
end

function ts_serve --description "Run a command behind a tailscale serve mapping that dies with its target"
    argparse -s 'u/url=' 'p/port=' 's/path=' -- $argv; or return 2
    set -q _flag_url; and test (count $argv) -gt 0; or begin
        echo "usage: ts_serve -u http://HOST:PORT [-p HTTPS_PORT] [-s PATH] command [args...]" >&2
        return 2
    end
    string match -rq '^https?://(?<host>[^/:]+):(?<tport>\d+)' -- $_flag_url; or begin
        echo "ts_serve: -u must look like http(s)://host:port" >&2
        return 2
    end
    set -q _flag_port; or set _flag_port 443

    set -l mapped_path /
    if set -q _flag_path
        set mapped_path (string replace -r '^/?' '/' -- $_flag_path)
    end
    # Always --set-path, even for '/': `off` without a path removes every handler on the port.
    set -l serve_args --https=$_flag_port "--set-path=$mapped_path"

    # A path another mapping owns is refused: `serve --bg` overwrites the handler, and
    # the other run's janitor would then tear down the route we just installed. Re-applying
    # an identical mapping is a no-op (measured), so a re-run has no route to gain anyway.
    set -l owner (ts_mapped_target $mapped_path)
    if test -n "$owner"
        echo "ts_serve: $mapped_path already maps $owner; stop that run first" >&2
        return 2
    end

    # `serve status` is persistent config, not live routing: the probe below is what
    # proves a request actually reaches the target.
    tailscale serve --bg $serve_args $_flag_url; or return 1

    # Janitor: own session (setsid -f), no signal traps. Waits for the target to
    # come up, then for it to go away, then unmaps. The grace loop also gives up
    # when the launching shell dies, so an aborted or fast-failing run loses its
    # route within one poll instead of holding it for the whole grace.
    # ponytail: 60s startup grace, 1s poll, and the janitor keys on host:port rather
    # than on this run, so a target that boots after the grace loses its route. The
    # occupancy check above means no two runs share a path, so a janitor can only tear
    # down the mapping it made.
    # kill -0 on the shell pid also misreads a recycled pid; that falls back to
    # waiting out the grace, i.e. the old behaviour.
    if not command -q setsid bash
        echo "ts_serve: no setsid/bash, so an aborted run leaks $mapped_path" >&2
    else
        setsid -f bash -c '
            host=$1 port=$2 parent=$3; shift 3
            alive() { (exec 3<>/dev/tcp/$host/$port) 2>/dev/null; }
            for _ in $(seq 60); do alive && break; kill -0 "$parent" 2>/dev/null || break; sleep 1; done
            if alive; then while alive; do sleep 1; done; fi
            tailscale serve "$@" off
        ' ts_serve $host $tport $fish_pid $serve_args >/dev/null 2>&1 </dev/null
    end

    # Unmapped => Serve's own "404 page not found" (19 bytes); a dead target is 502.
    # A live target's own default Go 404 is byte-identical, so trust the 404 only when
    # the handler is genuinely absent.
    set -l probe_root (string replace -r '/+$' '' -- $mapped_path)
    set -l probe (curl -sS -m 5 -o /dev/null -w '%{http_code} %{size_download}' \
        -- "https://"(ts_host)":$_flag_port$probe_root/")
    test "$probe" != '000 0'; or echo "ts_serve: routing of $probe_root not verified (curl failed)" >&2
    set -l routed (ts_mapped_target $mapped_path)
    if test "$probe" = '404 19'; and test -z "$routed"
        echo "ts_serve: tailscale serve is not routing $probe_root, aborting" >&2
        tailscale serve $serve_args off; or begin
            echo "ts_serve: abort cleanup failed; $mapped_path may still proxy $_flag_url" >&2
        end
        return 1
    end

    $argv
    set -l exit_code $status

    # Clean-path teardown, keyed on the target's own liveness — the same TCP test the
    # janitor uses, so the two paths cannot disagree about one target (curl would
    # misread a non-HTTP target as dead). dsh wraps env+gamemode, which can
    # return while the app still serves, so an answering target stays owned by its
    # janitor rather than being unmapped here.
    if not command -q bash
        echo "ts_serve: no bash; $mapped_path left to its janitor" >&2
    else if bash -c '(exec 3<>/dev/tcp/"$1"/"$2") 2>/dev/null' x "$host" "$tport"
        echo "ts_serve: $_flag_url still answering; $mapped_path left to its janitor" >&2
    else
        # The janitor may have unmapped first, and `off` on an unmapped path exits
        # 1 ("handler does not exist", measured) — check, do not treat that as a leak.
        set -l handler (ts_mapped_target $mapped_path)
        test -n "$handler"; or return $exit_code
        tailscale serve $serve_args off
        test $status = 0; or begin
            # The janitor can win the race between our status check and `off` (1s poll
            # vs. a ~100ms window); only a handler still present is a real leak.
            set -l still (ts_mapped_target $mapped_path)
            test -n "$still"; and echo "ts_serve: teardown failed; $mapped_path may still proxy $_flag_url" >&2
        end
    end
    return $exit_code
end

function serve_dsh
    set -l PUBLIC_HOST (ts_host)
    # wdsh is the target command itself: fish resolves the function before the
    # binary, and wdsh routes --public-url runs through gamemode (VRR off, LACT
    # LLM) like a direct run, so VRR/LACT stay in one place.
    ts_serve -u http://127.0.0.1:3080 -s /dsh \
        wdsh --public-url "https://$PUBLIC_HOST/dsh" --trusted-host $PUBLIC_HOST $argv
end

function serve_pi
    set -l PUBLIC_HOST (ts_host)
    ts_serve -u http://127.0.0.1:8504 -s /pi wpi $argv
end
