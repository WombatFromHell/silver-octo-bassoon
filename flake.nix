{
  description = "Ansible deployment repo: dev shell plus a disposable qemu VM for end-to-end playbook testing";

  inputs = {
    nixpkgs.url = "https://flakehub.com/f/NixOS/nixpkgs/0.1";
  };

  outputs = {
    self,
    nixpkgs,
  }: let
    system = "x86_64-linux";
    pkgs = nixpkgs.legacyPackages.${system};

    # Pinned guest images (fixed-output): every run tests against the same bits, and
    # the fetchurl cache is read-only, so a run can never mutate the base.
    # Arch publishes the cloud image nightly, so this dated URL is replaced by the next
    # build and a fresh fetch eventually 404s - re-pin url + hash then.
    archImage = pkgs.fetchurl {
      url = "https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg-20261115.625457.qcow2";
      hash = "sha256-29AoMPbrD+B+9uXtrduui1d85CltnnkRiQRwTM4KH2A=";
    };

    # Fedora Cloud Base: a plain systemd guest with cloud-init, so the seed drive can
    # create our `ansible` user and sshd comes up. The ostree images (Silverblue/Kinoite)
    # ship no credentials at all, so they are not loggable.
    # Fedora 45 -- 44 is deprecated. Fedora 45's python3 is 3.15, which ansible-core
    # 2.21.5 cannot run module payloads on (`dataclasses._is_type` is gone), so the guest
    # also installs python3.14 and inventory/host_vars/e2e-fedora.yml points Ansible at
    # it. Upgrade path: newer ansible-core, then drop that pin.
    # Fedora keeps release images forever, so this pin does not rot like Arch's.
    fedoraImage = pkgs.fetchurl {
      url = "https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2";
      hash = "sha256-UL3F5w9qJPVAky0VQRwcaun8+kD7mQ2HbYPFzII7KtA=";
    };

    # One app per guest. E2E_IMAGE is the qcow2; E2E_GUEST names the inventory host.
    guestApp = guest: image: text: {
      type = "app";
      program = "${pkgs.writeShellApplication {
        name = "ansible-e2e-${guest}";
        # No pkgs.openssh: the host's /etc/ssh/ssh_config includes crypto-policies, which
        # names mlkem768* KEX and gssapikexalgorithms that Nix's OpenSSH build rejects.
        runtimeInputs = [pkgs.qemu pkgs.cloud-utils pkgs.ansible];
        runtimeEnv = {
          E2E_IMAGE = toString image;
          E2E_GUEST = guest;
        };
        inherit text;
      }}/bin/ansible-e2e-${guest}";
    };
    deploy = ''exec ./tests/e2e/vm.sh "$@"'';
    bootOnly = ''exec ./tests/e2e/vm.sh --boot-only "$@"'';
  in {
    devShells.${system}.default = pkgs.mkShell {
      packages = with pkgs; [qemu cloud-utils ansible ansible-lint];
      E2E_IMAGE = toString archImage;
      E2E_IMAGE_FEDORA = toString fedoraImage;
    };

    apps.${system} = {
      # Run from the repo root: every app invokes ./tests/e2e/vm.sh, which cds itself.
      # .#test is the Arch target; .#test-fedora is the Fedora Cloud Base one.
      test = guestApp "arch" archImage deploy;
      test-arch = guestApp "arch" archImage deploy;
      test-fedora = guestApp "fedora" fedoraImage deploy;
      vm-up = guestApp "arch" archImage bootOnly;
      vm-up-fedora = guestApp "fedora" fedoraImage bootOnly;
    };
  };
}
