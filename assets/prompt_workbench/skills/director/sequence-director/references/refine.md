# Refine the selected segment

Return the complete replacement design for `director.selected` with its original ID. Apply `director.request`, including local exceptions to the brief. Preserve unaffected choices.

Use only the selected segment's submitted active sources. If neither a segment lock nor a film writer fixes the choice, retain the current writer unless `director.reselect_skill` is true. Describe local changes to voice or delivery in `intent`. Leave film continuity unchanged.

Check the previous closing, next opening and both joins after any change to timing, bindings or transition. Check distant consequences too, such as a costume that reappears or an earlier setup for a later line. Put proposed edits to other segments in `suggestions`. Leave those segments unchanged.
