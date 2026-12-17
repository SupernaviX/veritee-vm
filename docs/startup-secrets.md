# Loading secrets before app startup

Add a `startup_secrets` object to the application's `metadata.json` with the
provider, vault name and secret names. Veritee measures that declaration with
the app disk. Keep the values in Azure Key Vault.

```json
{
  "startup_secrets": {
    "provider": "azure_key_vault",
    "vault_name": "my-app-secrets",
    "secret_names": ["demo-token"]
  }
}
```

`create-vm` reads the list from the package and asks once before granting access
in Azure. Packaging declares the app's requirements. Deployment authorizes the
new VM identity to read those specific secrets. Confirm the displayed list in a
terminal, or use `--approve-startup-secrets` for a package you have reviewed in
automation. Packages with no startup secrets skip this prompt.

At VM boot, the shared launcher checks the deployment approval, authenticates
to Key Vault using the VM's managed identity, and fetches the latest version of
each listed secret. It writes the values into guest tmpfs and mounts them as
read-only files in the Compose `app` service under `/run/secrets/<name>`. Read
the file from the app or set its existing `*_FILE` option if it supports one.
The guest starts Compose after all required values are available.

## Azure setup

- Use an existing RBAC-enabled Key Vault in the VM's subscription and in a
  separate resource group from the VM. Use a separate vault for TLS.
- The identity uploading values needs secret write access such as
  `Key Vault Secrets Officer`. The identity deploying the VM needs to read
  the vault and secret resource metadata and create and remove
  `Key Vault Secrets User` role assignments at the secret scopes. Before
  converting or uploading the VHD, `create-vm` checks each name and the Azure
  CLI identity's available role assignment permissions through Azure Resource
  Manager. Secret values are fetched by the VM's system-assigned identity at
  boot. Azure evaluates any conditions when it creates the assignments.
  [Azure Key Vault RBAC](https://learn.microsoft.com/en-us/azure/key-vault/general/rbac-guide)
- The guest needs HTTPS access to the vault's public Azure endpoint.
  Packaging adds that destination to the platform egress policy. The app
  receives the files and uses its regular network restrictions.

## Deploy the example

[`examples/startup-secrets`](../examples/startup-secrets) is a small web app
that runs as a non-root user. It reads `/run/secrets/demo-token` before listening
and responds with the fixed text `Startup secret loaded`.

1. Copy the example to a fresh folder. Set `base_os_image` to an exact image
   reference from your Warden's approved OS list. Set `startup_secrets.vault_name`
   to your app vault and replace both hostnames in `run.d/Caddyfile.template`.
   Use a Warden that supports this startup recipe if you plan to register
   the example. [Approved OS selection](os-release-approval.md#accepted-os-selection)

   ```sh
   app_dir=../startup-secrets-demo
   cp -a examples/startup-secrets "$app_dir"
   export VERITEE_WARDEN_URL=https://warden.example.com
   veritee os-release list
   ```

2. Upload a demo value to the app vault. Use a file outside the project
   directory when uploading real credentials. [Azure CLI reference](https://learn.microsoft.com/en-us/cli/azure/keyvault/secret?view=azure-cli-latest#az-keyvault-secret-set)

   ```sh
   app_vault=my-app-secrets
   demo_file=$(mktemp)
   printf '%s' 'example-only-value' > "$demo_file"
   az keyvault secret set --vault-name "$app_vault" --name demo-token \
     --file "$demo_file" --encoding utf-8 --output none
   unlink "$demo_file"
   ```

3. Package and deploy from the Veritee checkout. This example uses public HTTPS
   and a TLS vault containing a certificate for both hostnames.
   [TLS setup](operator-guide.md#azure_vault)

   ```sh
   tls_vault=my-tls-vault
   veritee validate-dapp --app-dir "$app_dir" \
     --tls-mode azure_vault --tls-keyvault-name "$tls_vault"
   veritee package-dapp-deployable-vm-image --app-dir "$app_dir" \
     --tls-mode azure_vault --tls-keyvault-name "$tls_vault"
   veritee create-vm --azuresnp
   ```

   Confirm the app vault and `demo-token` in the prompt. For automation,
   add `--approve-startup-secrets` to the normal non-interactive deployment
   arguments. The preflight validates the project locally. The vault lookup
   and access grants happen during `create-vm`. [VM deployment](operator-guide.md#deploying-an-azure-confidential-vm)

4. Point the two hostnames at the VM's public IP. Request the API host you set
   in the Caddyfile. The response checks app readiness separately from the
   attestation endpoint.

   ```sh
   app_host=startup-secrets.example.com
   curl --fail --silent --show-error "https://$app_host/"
   ```

   To register the deployment, use the same source folder and packaged metadata.

   ```sh
   veritee register-app --app-dir "$app_dir" \
     --metadata-path local-azure-snp/metadata.json --poll
   ```

## Rotation and startup errors

- To rotate a value, upload a new version under the same name and reboot the
  VM. The declaration and app measurement stay the same. Adding or removing a
  name or changing the vault requires packaging and registering a new image.
- If deployment fails on `roleAssignments/write`, check the deployer's role at
  the app vault. If startup fails, check the deployed identity's role on each
  secret, the current versions and the vault's network settings. Allow time
  for new grants to propagate and check the existing VM before retrying
  provisioning.
- Azure and the vault administrators are trusted with the values. Warden
  reproduces the vault and name declaration. The values reach the app only
  at runtime, and the app controls how it uses them.
