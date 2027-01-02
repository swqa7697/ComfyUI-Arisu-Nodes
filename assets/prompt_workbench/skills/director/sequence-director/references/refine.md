# Refine the selected segment

Treat local exceptions in `director.request` as changes to this design only. Preserve unaffected choices. Put local voice or delivery changes in `intent` and leave film continuity unchanged.

Use only the selected segment's submitted active sources. If neither a segment lock nor a film writer fixes the choice, retain the current writer unless `director.reselect_skill` is true.

Recheck both joins after changing timing, bindings or transition. Look for distant consequences such as a costume that reappears or an earlier setup for a later line.
