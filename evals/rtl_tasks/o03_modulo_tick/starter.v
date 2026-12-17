module decade_marker (
    input  wire        clk,
    input  wire        rst,
    output reg  [15:0] count,
    output wire        tenth
);
    assign tenth = (count % 16'd10) == 16'd9;

    always @(posedge clk) begin
        if (rst)
            count <= 16'd0;
        else if (count == 16'd59999)
            count <= 16'd0;
        else
            count <= count + 16'd1;
    end
endmodule
