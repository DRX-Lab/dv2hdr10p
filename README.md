
# dv2hdr10p

CLI tool to convert **Dolby Vision XML (DVMD)** metadata into **HDR10+ Profile B classic JSON**.

* Metadata-only (no video or container handling)
* Preserves original timeline frame positions
* Compatible with `hdr10plus_tool.py` (`inject` / `plot`)

## Usage

```bash
python dv2hdr10p.py convert -i input.xml -o output.json
````
