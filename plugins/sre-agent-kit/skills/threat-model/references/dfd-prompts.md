# Data-flow prompts (answer each in the model)
1. Where does *any* text authored by someone other than the maintainer enter the system? (repo files, PR titles,
   issue bodies, tool outputs, web pages, logs)
2. Which components turn text into a decision (a score, a command, a file edit)? Is that component
   deterministic code or a model?
3. What identities and credentials does each component run with? Where do they come from?
4. Which components can write to disk, the network, a cluster, or a cloud account? Through which tool?
5. Where are results persisted and who reads them later (reports, CI artifacts, SARIF, PR comments)?
6. What happens if each component receives hostile input, lies, or is unavailable?
7. Which boundaries are enforced by code, which by configuration, which by convention?
