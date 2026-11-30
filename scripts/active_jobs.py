from workbench import db

db.init()
print(db.rows('SELECT count(*) AS count FROM jobs WHERE status IN (?,?)',('running','queued'))[0]['count'])
