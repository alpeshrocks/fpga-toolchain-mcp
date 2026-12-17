module decade_marker (
    input  wire        clk,
    input  wire        rst,
    output reg  [15:0] count,
    output wire        tenth
);
    // A second, small counter tracks count modulo 10, so no divider is built.
    // 60000 is a multiple of 10, so both counters wrap together.
    reg [3:0] phase;

    assign tenth = (phase == 4'd9);

    always @(posedge clk) begin
        if (rst) begin
            count <= 16'd0;
            phase <= 4'd0;
        end else begin
            count <= (count == 16'd59999) ? 16'd0 : count + 16'd1;
            phase <= tenth ? 4'd0 : phase + 4'd1;
        end
    end
endmodule
