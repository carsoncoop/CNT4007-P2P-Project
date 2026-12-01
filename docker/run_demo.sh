# run_demo.sh
#
# Runs the 20 MB demo on 6 Docker containers. Run it from the repo root:
#   sh docker/run_demo.sh
#
# 1. Makes a fresh working folder for each peer in docker_demo/<peerID>/
#    with Common.cfg and docker/PeerInfo.cfg in it
# 2. Puts a random 20 MB file in peer 1001's folder (the only one with a 1)
# 3. Starts all 6 containers and waits for every peer to exit
# 4. Checks that every peer ended up with the same file
set -e

rm -rf docker_demo
for id in 1001 1002 1003 1004 1005 1006; do
    mkdir -p docker_demo/$id
    cp Common.cfg docker_demo/$id/
    cp docker/PeerInfo.cfg docker_demo/$id/
done
mkdir -p docker_demo/1001/peer_1001
head -c 20971520 /dev/urandom > docker_demo/1001/peer_1001/thefile.dat

docker compose up
docker compose down

echo
echo "Every line below should have the same hash:"
shasum docker_demo/*/peer_*/thefile.dat
